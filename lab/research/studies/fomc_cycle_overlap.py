"""Overlap kill-check for fomc-cycle-even-weeks (queue row 34), pre-registered in its toml and run before develop.

    python -m lab.research.studies.fomc_cycle_overlap      # dev window only; writes lab/results/fomc_cycle_overlap.json

Is the FOMC-cycle rule a re-run of the calendar rules already tried? For each grid trial, the dev sessions whose return
it holds (SPY in market) are compared with the sessions turn-of-month holds at its dev-selected config (the last 3 to the
first 3 sessions of a month) and the session pre-fomc holds at its dev-selected config (the statement day's return).
The toml stops the row if, for every trial, more than 60% of its in-market sessions are such sessions. It records the
mean 13-week T-bill over the dev dates too. No return is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import FOMC_SNAPSHOT

EXPERIMENT = 'fomc-cycle-even-weeks'
OUT = registry.RESULTS / 'fomc_cycle_overlap.json'
LIMIT = 0.60


def selected(name: str) -> dict:
    return json.loads((registry.RESULTS / f'{name}.json').read_text())['selected']


def calendar_sessions(index: pd.DatetimeIndex, statements, before: int, after: int) -> pd.Series:
    """True on turn-of-month sessions (the last ``before`` and first ``after`` of each month) and statement days."""
    month = pd.Series(index.to_period('M'), index=index)
    turn = (month.groupby(month).cumcount(ascending=False) < before) | (month.groupby(month).cumcount() < after)
    return turn | index.isin(pd.DatetimeIndex(pd.to_datetime(list(statements))))


def study(exp: registry.Experiment | None = None, prices: dict | None = None, statements=None,
          tbill: pd.Series | None = None) -> dict:
    """``statements`` and ``tbill`` replace the committed FOMC snapshot and Yahoo ^IRX in tests."""
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    statements = statements if statements is not None else json.loads(FOMC_SNAPSHOT.read_text())
    prices = prices if prices is not None else exp.prices()
    full = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    index = full['close'].index[full['close']['SPY'].notna()]
    tom, fomc = selected('turn-of-month'), selected('pre-fomc')
    if fomc != {'days_before': 1, 'hold_after': 0}:
        raise ValueError(f'pre-fomc selected {fomc}: this check assumes the statement-day config')
    known = calendar_sessions(index, statements, tom['before'], tom['after']).loc[start:end]
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'sessions': len(known),
                 'calendar_share_of_dev': round(float(known.mean()), 4), 'turn_of_month': tom, 'weeks': {}}
    for weeks in exp.grid['weeks']:
        w = STRATEGIES[exp.strategy](full, weeks=weeks, statements=statements)
        held = (w['SPY'].shift(1) > 0).reindex(index).loc[start:end]   # the sessions whose return it holds
        share = round(float(known[held].mean()), 4)
        out['weeks'][','.join(map(str, weeks))] = {'in_market_share': round(float(held.mean()), 4),
                                                   'calendar_share': share, 'over_limit': share > LIMIT}
    out['all_over_limit'] = all(v['over_limit'] for v in out['weeks'].values())
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('overlap ' + ' '.join(f"{k}={v['calendar_share']}" for k, v in out['weeks'].items())
          + f" stop={out['all_over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()

"""Write-up check for bitcoin-hash-ribbons (queue row 42), dev window only; it changes no pre-registered bar.

    python -m lab.research.studies.hash_ribbons_start_check   # writes lab/results/hash_ribbons_start_check.json

The selected edwards trial waits for its first recovery cross, so it is in cash from 2014-09-17 to its first entry,
through the late-2014 fall, by construction rather than by signal. This books buy-and-hold BTC/USD over the trial's
own days (from its first entry to the end of dev) beside the full-window benchmark the develop bar used, so the
write-up and the research-review can see how much of the edge is that start.
"""
from __future__ import annotations

import json

from lab.research import metrics, registry

EXPERIMENT = 'bitcoin-hash-ribbons'
OUT = registry.RESULTS / 'hash_ribbons_start_check.json'
KEYS = ('start', 'end', 'days', 'cagr', 'sharpe', 'max_dd')


def study(exp: registry.Experiment | None = None, prices: dict | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    state = registry.load_state(EXPERIMENT)
    trial_start = state['dev_stats']['start']
    prices = prices if prices is not None else exp.prices()
    r = prices['close'][exp.benchmark].loc[:end].dropna().pct_change().dropna()
    full, own = metrics.summary(r.loc[start:end]), metrics.summary(r.loc[trial_start:end])
    return {'experiment': EXPERIMENT, 'selected': state['selected'],
            'btc_full_dev': {k: full.get(k) for k in KEYS}, 'btc_from_first_entry': {k: own.get(k) for k in KEYS},
            'trial': {k: state['dev_stats'].get(k) for k in KEYS}}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))


if __name__ == '__main__':
    main()

"""Data probe for fx-carry-etf-ls (#1008): can the research runner reach every input the experiment reads?

    python -m lab.research.studies.fx_carry_data      # coverage only: first/last dates and counts, never a price or a return

The first develop dispatch (run 38619484089) appended no trial and wrote no result: ``python -m lab develop`` prints
a failing spec's error and exits 0, and the runner's log is not readable from an agent session. This probe records,
for each FRED rate series and each traded fund, which source answered, the first and last observation and the
count, or the error, in ``lab/results/fx_carry_data.json``, so the results PR shows what failed.
"""
from __future__ import annotations

import json

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'fx_carry_data.json'


def probe() -> dict:
    exp = registry.Experiment.load('fx-carry-etf-ls')
    out: dict = {'fred': {}, 'yahoo': {}}
    for series in [*exp.fixed['rates'].values(), exp.fixed['usd_rate']]:
        try:
            s = data.fred(series, refresh=True)
            out['fred'][series] = {'first': str(s.index[0].date()), 'last': str(s.index[-1].date()), 'n': len(s)}
        except Exception as exc:  # noqa: BLE001 - the probe reports, it does not stop
            out['fred'][series] = {'error': f'{type(exc).__name__}: {exc}'[:300]}
    for symbol in [*exp.universe, exp.benchmark]:
        try:
            df = data.bars(symbol)
            out['yahoo'][symbol] = {'first': str(df.index[0].date()), 'last': str(df.index[-1].date()), 'n': len(df)}
        except Exception as exc:  # noqa: BLE001
            out['yahoo'][symbol] = {'error': f'{type(exc).__name__}: {exc}'[:300]}
    return out


def main() -> None:
    out = probe()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == '__main__':
    main()

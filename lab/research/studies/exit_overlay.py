"""Base strategy vs its ATR exit overlay on the same windows, data and stressed costs.

Compares each live sleeve's selected configuration with the configuration its
``*-atr-stop`` experiment selected on the development window. Holdout numbers are only
computed for configurations whose holdout the registry has already recorded (no extra
looks); the development grid is summarised from ``results/trials.jsonl``.

    python -m lab.research.studies.exit_overlay
"""
import json

import numpy as np
import pandas as pd

from lab.research import metrics, registry

PAIRS = {'etf-sma-trend': 'etf-sma-trend-atr-stop',
         'crypto-trend': 'crypto-trend-atr-stop',
         'crypto-trend-basket': 'crypto-trend-basket-atr-stop'}
OUT = registry.RESULTS / 'exit_overlay.json'


def stats(r: pd.Series, daily: pd.DataFrame) -> dict:
    s = metrics.summary(r, daily)
    monthly = (1 + r).groupby(r.index.to_period('M')).prod() - 1
    tail = r.sort_values().iloc[:max(1, int(len(r) * 0.05))]
    d = daily.loc[r.index]
    return {'sharpe': s['sharpe'], 'cagr': s['cagr'], 'vol': s['vol'], 'max_dd': s['max_dd'],
            'worst_month': float(monthly.min()), 'cvar_5': float(tail.mean()),
            'worst_day': float(r.min()), 'turnover_per_year': s['turnover_per_year'],
            'cost_drag_per_year': s['cost_drag_per_year'], 'avg_exposure': s['avg_exposure'],
            'time_in_market': float((d['exposure'] > 1e-9).mean()), 't_stat': s['t_stat'],
            'days': s['days']}


def grid_summary(name: str, base_sharpe: float) -> dict:
    rows = registry.trial_rows(name)
    sh = np.array([r['sharpe'] for r in rows])
    by = {}
    for key in ('exit_trigger', 'exit_trailing', 'exit_tp', 'exit_cooloff', 'exit_k'):
        by[key] = {str(v): round(float(np.median([r['sharpe'] for r in rows if r['config'][key] == v])), 3)
                   for v in sorted({r['config'][key] for r in rows}, key=str)}
    return {'configs': len(rows), 'median_sharpe': round(float(np.median(sh)), 3),
            'share_beating_base': round(float((sh > base_sharpe).mean()), 3),
            'median_sharpe_by_param': by}


def compare(base_name: str, overlay_name: str) -> dict:
    exp_b, exp_o = registry.Experiment.load(base_name), registry.Experiment.load(overlay_name)
    st_b, st_o = registry.load_state(base_name), registry.load_state(overlay_name)
    prices = exp_b.prices()
    out = {'base_config': st_b['selected'], 'overlay_config': st_o['selected'],
           'overlay_verdict': st_o.get('verdict'), 'overlay_dev_dsr': st_o['dev_dsr'],
           'overlay_trials': st_o['trials'], 'windows': {}}
    runs = {'base': registry.simulate(exp_b, prices, st_b['selected'], exp_b.stress_cost_bps),
            'overlay': registry.simulate(exp_o, prices, st_o['selected'], exp_o.stress_cost_bps)}
    windows = {'dev': exp_b.dev}
    if st_o.get('holdout') and st_b.get('holdout'):
        windows['holdout'] = exp_b.holdout
    for label, window in windows.items():
        out['windows'][label] = {k: stats(registry._window(res.net, *window), res.daily)
                                 for k, res in runs.items()}
    out['dev_grid'] = grid_summary(overlay_name, out['windows']['dev']['base']['sharpe'])
    return out


def main():
    report = {base: compare(base, overlay) for base, overlay in PAIRS.items()}
    OUT.write_text(json.dumps(report, indent=1, default=str) + '\n')
    cols = ['sharpe', 'cagr', 'max_dd', 'worst_month', 'cvar_5', 'turnover_per_year',
            'cost_drag_per_year', 'time_in_market', 'avg_exposure']
    for base, rep in report.items():
        print(f"\n{base}  overlay {PAIRS[base]} ({rep['overlay_verdict']}, DSR {rep['overlay_dev_dsr']:.2f})")
        print(f"  overlay config: { {k: v for k, v in rep['overlay_config'].items() if k.startswith('exit_')} }")
        print('  ' + ' '.join(f'{c[:11]:>11}' for c in ['window'] + cols))
        for window, pair in rep['windows'].items():
            for who, s in pair.items():
                print('  ' + f'{window + "/" + who:>11} ' + ' '.join(f'{s[c]:11.3f}' for c in cols))
        g = rep['dev_grid']
        print(f"  dev grid: {g['configs']} configs, median Sharpe {g['median_sharpe']}, "
              f"{g['share_beating_base']:.0%} beat the base; by param {g['median_sharpe_by_param']}")


if __name__ == '__main__':
    main()

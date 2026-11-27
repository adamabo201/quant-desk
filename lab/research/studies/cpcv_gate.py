"""Combinatorial purged CV (CPCV) re-score of the PASS/INCUBATE experiments: a second overfitting check next to DSR.

    python -m lab.research.studies.cpcv_gate          # needs skfolio (requirements-research.txt)
    python -m lab.research.studies.cpcv_gate --experiment cpcv-gate-check-2026-11

Experiment ``lab/experiments/cpcv-gate-check.toml`` (pre-registered, issue #81; results ``cpcv_gate.json``), or a later
dated configuration with the same settings, its own pinned targets and its own ``study = "cpcv_gate_<date>"``, which
names its results file (#2886). For
every target experiment:

* Every configuration of its current grid is backtested with ``registry.simulate`` at its stressed cost, with the
  price panel cut at its development end, and sliced to its development window. No holdout row is read.
* ``skfolio.model_selection.CombinatorialPurgedCV`` splits the dev rows into 10 folds, 2 of them test folds per split
  (45 splits, 9 paths), purging 5 rows next to and embargoing 21 rows after each test fold.
* On each split the configuration with the highest training Sharpe is selected (the gate's own rule). Its rank among
  all configurations on the test rows gives the Bailey et al. (2017) logit; PBO is the share of splits whose logit is
  <= 0 (the selected configuration ranks at or below the median out of sample).
* The selected configurations' test-fold returns are stitched into 9 full-length paths (``get_path_ids``); the
  annualized Sharpe of each path shows what the selection procedure earns out of sample.

Agreement (fixed in advance): CPCV supports the gate's dev evidence if PBO < 0.5 (n/a for one configuration) and at
least 8 of 9 paths have Sharpe > 0. Nothing here changes the gate, a verdict, a bar or an allocation.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.data import loaders as data

EXPERIMENT = 'cpcv-gate-check'
STUDY = 'cpcv_gate'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
MIN_POSITIVE_PATHS = 8
MAX_PBO = 0.5


def spec(experiment: str = EXPERIMENT) -> dict:
    exp = registry.Experiment.load(experiment)
    dated = isinstance(exp.study, str) and exp.study.startswith(f'{STUDY}_')
    if exp.kind != 'gate_study' or not (exp.study == STUDY or dated) or exp.live is not False or exp.holdout[0] != 'none':
        raise SystemExit(f'{experiment}: not a {STUDY} gate_study with live = false and no holdout')
    f = exp.fixed
    # the toml's study names its results file, which the leaderboard row (registry.study_row) reads
    return {'experiment': experiment, 'results': exp.study, 'targets_rule': f['targets'],
            'targets': list(exp.universe), 'n_folds': int(f['n_folds']), 'n_test_folds': int(f['n_test_folds']),
            'purged_size': int(f['purged_size']), 'embargo_size': int(f['embargo_size'])}


def dev_returns(name: str) -> tuple[pd.DataFrame, list[dict]]:
    """Stressed net daily returns of every grid configuration on the experiment's dev window (prices cut there)."""
    exp = registry.Experiment.load(name)
    prices = {k: v.loc[:exp.dev[1]] for k, v in exp.prices().items()}
    configs = exp.configs()
    cols = {}
    for i, config in enumerate(configs):
        r = registry.simulate(exp, prices, config, exp.stress_cost_bps).net
        cols[i] = r.loc[exp.dev[0]:exp.dev[1]]
    frame = pd.DataFrame(cols)
    return frame.loc[frame.notna().any(axis=1)].fillna(0.0), configs


def make_splits(n_rows: int, n_folds: int, n_test_folds: int, purged_size: int, embargo_size: int):
    """(splits, path_ids, n_paths) from skfolio; each split is (train_rows, [test_rows per test fold])."""
    from skfolio.model_selection import CombinatorialPurgedCV  # research-only dependency, imported lazily

    cv = CombinatorialPurgedCV(n_folds=n_folds, n_test_folds=n_test_folds, purged_size=purged_size,
                               embargo_size=embargo_size)
    splits = [(np.asarray(train), [np.asarray(t) for t in tests]) for train, tests in cv.split(np.zeros((n_rows, 1)))]
    return splits, np.asarray(cv.get_path_ids()), int(cv.n_test_paths)


def _sharpes(x: np.ndarray) -> np.ndarray:
    sd = x.std(axis=0, ddof=1)
    return np.divide(x.mean(axis=0), sd, out=np.zeros(x.shape[1]), where=sd > 0)


def _rank(values: np.ndarray, i: int) -> float:
    """1-based rank of values[i] (ties averaged), 1 = worst."""
    return float((values < values[i]).sum() + ((values == values[i]).sum() + 1) / 2)


def cpcv_scores(R: pd.DataFrame, splits, path_ids: np.ndarray, n_paths: int) -> dict:
    """Selection by training Sharpe on each split; PBO logits and stitched out-of-sample paths."""
    x = R.to_numpy(dtype=float)
    m = x.shape[1]
    logits, chosen = [], []
    pieces: list[list[tuple[np.ndarray, np.ndarray]]] = [[] for _ in range(n_paths)]
    for s, (train, tests) in enumerate(splits):
        best = int(np.argmax(_sharpes(x[train])))
        chosen.append(best)
        test = np.concatenate(tests)
        if m > 1:
            omega = _rank(_sharpes(x[test]), best) / (m + 1)
            logits.append(math.log(omega / (1 - omega)))
        for j, rows in enumerate(tests):
            pieces[int(path_ids[s, j])].append((rows, x[rows, best]))
    paths = []
    for p in pieces:
        rows = np.concatenate([r for r, _ in p])
        vals = np.concatenate([v for _, v in p])
        order = np.argsort(rows, kind='stable')
        paths.append(pd.Series(vals[order], index=R.index[rows[order]]))
    path_sharpes = [metrics.sharpe(p) for p in paths]
    return {
        'configs': m, 'splits': len(splits), 'paths': n_paths,
        'pbo': (float(np.mean(np.asarray(logits) <= 0)) if logits else None),
        'logit_median': (float(np.median(logits)) if logits else None),
        'path_sharpes': [round(v, 4) for v in path_sharpes],
        'paths_positive': int(sum(v > 0 for v in path_sharpes)),
        'path_sharpe_median': float(np.median(path_sharpes)),
        'path_sharpe_min': float(np.min(path_sharpes)),
        'selected_counts': {int(k): int(v) for k, v in zip(*np.unique(chosen, return_counts=True))},
        'rows_per_path': sorted({len(p) for p in paths}),
    }


def agrees(scores: dict, n_paths: int) -> tuple[bool, str]:
    need = MIN_POSITIVE_PATHS if n_paths == 9 else math.ceil(MIN_POSITIVE_PATHS / 9 * n_paths)
    pbo_ok = scores['pbo'] is None or scores['pbo'] < MAX_PBO
    paths_ok = scores['paths_positive'] >= need
    pbo_txt = 'n/a (one configuration)' if scores['pbo'] is None else f"{scores['pbo']:.2f}"
    why = (f"PBO {pbo_txt} (needs < {MAX_PBO}); {scores['paths_positive']}/{n_paths} paths with Sharpe > 0 "
           f"(needs {need}); median path Sharpe {scores['path_sharpe_median']:.2f}")
    return pbo_ok and paths_ok, why


def rescore(name: str, cfg: dict, loaded: dict | None = None) -> dict:
    state = registry.load_state(name)
    R, configs = dev_returns(name)
    if loaded is not None:  # what the trial fingerprint hashes (#2099)
        loaded[name] = {'state': state, 'returns': R, 'configs': configs}
    splits, path_ids, n_paths = make_splits(len(R), cfg['n_folds'], cfg['n_test_folds'], cfg['purged_size'],
                                            cfg['embargo_size'])
    scores = cpcv_scores(R, splits, path_ids, n_paths)
    ok, why = agrees(scores, n_paths)
    gate_pick = next((i for i, c in enumerate(configs) if c == state.get('selected')), None)
    full = {i: metrics.sharpe(R[i]) for i in R.columns}
    return {
        'experiment': name, 'gate_verdict': state.get('verdict'), 'gate_dev_dsr': state.get('dev_dsr'),
        'gate_trials': state.get('trials'), 'grid_configs': len(configs), 'dev': [str(R.index[0].date()),
                                                                                   str(R.index[-1].date())],
        'rows': len(R), 'gate_selected': state.get('selected'), 'gate_selected_index': gate_pick,
        'gate_dev_sharpe_recorded': (state.get('dev_stats') or {}).get('sharpe'),
        'gate_dev_sharpe_recomputed': (round(full[gate_pick], 4) if gate_pick is not None else None),
        'best_full_dev_index': int(max(full, key=full.get)),
        'selected_counts': {str(configs[k]): v for k, v in scores.pop('selected_counts').items()},
        **scores, 'cpcv_agrees': ok, 'why': why,
    }


def append_trials(rows: list[dict], cfg: dict, at: str, loaded: dict, provenance: tuple[str | None, str]) -> None:
    """One row per target, stamped with the fingerprint of what ``rescore`` loaded (#2099)."""
    registry.append_trials([{
                'experiment': cfg['experiment'], 'at': at, 'kind': 'gate_study',
                'config': {'target': r['experiment'], **{k: cfg[k] for k in ('n_folds', 'n_test_folds', 'purged_size',
                                                                               'embargo_size')}},
                'configs': r['configs'], 'pbo': r['pbo'], 'paths_positive': r['paths_positive'],
                'path_sharpe_median': round(r['path_sharpe_median'], 4), 'cpcv_agrees': r['cpcv_agrees'],
                'sr_per_period': None} for r in rows], registry.input_fingerprint(loaded), provenance, path=TRIALS)


def write_markdown(res: dict, path) -> None:
    c = res['cpcv']
    lines = [
        f"# CPCV re-score of the PASS/INCUBATE experiments ({res['experiment']})", '',
        f"**{res['summary']['verdict_reason']}**", '',
        f"Combinatorial purged CV (skfolio {res['skfolio']}): {c['n_folds']} folds, {c['n_test_folds']} test folds, "
        f"purge {c['purged_size']} rows, embargo {c['embargo_size']} rows = 45 splits and 9 paths per experiment. "
        'Each experiment\'s current grid is backtested at its stressed cost on its own development window (prices cut '
        'at its dev end; no holdout row read). On each split the best training Sharpe is selected, as the gate does. '
        'Agreement (pre-registered): PBO < 0.5 and >= 8 of 9 paths with Sharpe > 0.', '',
        '| experiment | gate | trials | grid | dev DSR | PBO | median logit | paths > 0 | median path SR | min path SR | CPCV |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|',
    ]
    for r in res['targets']:
        pbo = '—' if r['pbo'] is None else f"{r['pbo']:.2f}"
        lg = '—' if r['logit_median'] is None else f"{r['logit_median']:.2f}"
        lines.append(f"| {r['experiment']} | {r['gate_verdict']} | {r['gate_trials']} | {r['grid_configs']} | "
                     f"{r['gate_dev_dsr']:.3f} | {pbo} | {lg} | {r['paths_positive']}/9 | "
                     f"{r['path_sharpe_median']:.2f} | {r['path_sharpe_min']:.2f} | "
                     f"{'agrees' if r['cpcv_agrees'] else '**disagrees**'} |")
    lines += ['', 'Reproduction check (the gate-selected configuration\'s dev Sharpe, recorded vs recomputed with prices '
              'cut at the dev end):', '']
    for r in res['targets']:
        lines.append(f"- {r['experiment']}: {r['gate_dev_sharpe_recorded']} vs {r['gate_dev_sharpe_recomputed']}; "
                     f"CPCV picked {len(r['selected_counts'])} distinct configuration(s) over 45 splits")
    lines += ['', '## Caveats', '']
    lines += [f'- {c}' for c in res['caveats']]
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.cpcv_gate')
    ap.add_argument('--experiment', default=EXPERIMENT, help='the pre-registered toml whose pinned targets to re-score')
    args = ap.parse_args(argv)
    import skfolio

    cfg = spec(args.experiment)
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    rows, loaded = [], {}
    for name in cfg['targets']:
        # The toml pins the targets by their verdict on its date, so one that has failed since is still re-scored
        # (its current verdict is the gate column); only a target with no results file stops the run (#2060).
        if registry.load_state(name).get('verdict') is None:
            raise SystemExit(f'{name}: no results file, so no gate verdict to re-score')
        rows.append(rescore(name, cfg, loaded))
        r = rows[-1]
        print(f"{name:30} configs={r['configs']:3} pbo={r['pbo']} paths+={r['paths_positive']}/9 "
              f"median_path_sr={r['path_sharpe_median']:.2f} {'agrees' if r['cpcv_agrees'] else 'DISAGREES'}")
    append_trials(rows, cfg, at, loaded, provenance)
    flagged = [r['experiment'] for r in rows if not r['cpcv_agrees']]
    reason = (f'CPCV agrees with the gate on all {len(rows)} pinned experiments.' if not flagged else
              f"CPCV disagrees with the gate on {len(flagged)} of {len(rows)}: {', '.join(flagged)}. No gate change here; "
              'see the recommendation.')
    res = {
        'experiment': cfg['experiment'], 'run_at': at, 'kind': 'gate_study', 'verdict': 'diagnostic',
        'skfolio': skfolio.__version__, 'data_version': data.DATA_VERSION, 'cpcv': cfg,
        'summary': {'verdict_reason': reason, 'agree': [r['experiment'] for r in rows if r['cpcv_agrees']],
                    'disagree': flagged},
        'recommendation': ('none: CPCV and the DSR gate agree' if not flagged else
                           'a separate, risk-reviewed change may add CPCV (PBO < 0.5, >= 8/9 positive paths) as an '
                           'extra, tightening dev check for future trials only; existing verdicts stand'),
        'targets': rows,
        'caveats': [
            f"Targets as pinned in lab/experiments/{cfg['experiment']}.toml: {cfg['targets_rule']}. The gate column "
            'is each one\'s verdict at run time, so a target that failed since is still re-scored on its dev window.',
            'Grids are each experiment\'s current grid; trials recorded earlier under other grids are not re-scored.',
            'The gate-selected configuration was chosen on the same dev window, so CPCV here tests the selection '
            'procedure, not new data; the holdout remains the out-of-sample test.',
            'Paths share most rows with each other (only the selected configuration differs by split), so the path '
            'Sharpes are strongly dependent; with one configuration all 9 paths equal the full dev series.',
            'Daily rows: purge 5 and embargo 21 rows guard serial correlation around test folds; strategy signals use '
            'trailing windows computed on the full dev history, which is causal and not label leakage.',
        ],
    }
    (RESULTS / f"{cfg['results']}.json").write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f"{cfg['results']}.md")
    print(reason)


if __name__ == '__main__':
    main()

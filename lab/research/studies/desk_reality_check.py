"""Desk-level reality check (E2, #2797): how good the best holdout result on each window would look by luck alone.

    python -m lab.research.studies.desk_reality_check     # the pre-registered run; reads recorded looks only

Experiment ``lab/experiments/desk-reality-check.toml`` (pre-registered; its [fixed] table is the spec). It runs no
backtest and triggers no holdout look: it reads every ``lab/results/<name>.json`` holdout already recorded, the
verdicts in ``lab/results/leaderboard.json``, the experiment tomls (for the families) and the 13-week T-bill yield.

* **Looks.** One per experiment with a stored stress equity series, its current holdout. A ``previous_holdouts``
  entry with the same config is the allowed ``DATA_VERSION`` re-look and counts once with it; one with another
  config counts as one more look. A holdout without an equity series (the prediction-market studies) is listed only.
* **Windows.** Looks are grouped by their recorded ``holdout_window``; windows starting within ``merge_start_days``
  of each other are also reported merged.
* **Luck hurdle.** The expected maximum Sharpe of N zero-skill trials (Bailey & López de Prado 2014,
  ``stats.expected_max_z``) times a cross-trial sigma: 1 / sqrt(years) (theory) and the sample sd of the window's
  Sharpes (empirical); N from the window's families through its effective N to its looks, and desk-wide.
* **Reality check.** On the window's series aligned on their common stored dates, over T-bills: White's (2000) RC
  and Hansen's (2005) consistent SPA p-value, stationary bootstrap, fixed seed; effective N is the participation
  ratio of their correlation matrix.
* **Output.** ``results/desk_reality_check.json`` and ``.md``, one trial row per window, and a ``luck_hurdle`` field
  beside each PASS and INCUBATE row of the leaderboard (``board_field``). Report-only: nothing reads it for a verdict.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.data import loaders as data
from lab.research import registry
from lab.research.discovery import stats

EXPERIMENT = 'desk-reality-check'
STUDY = 'desk_reality_check'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
EXPERIMENTS = registry.EXPERIMENTS
QUALIFIED = ('PASS', 'INCUBATE')
FILE = f'{STUDY}.json'


# ---------------------------------------------------------------- the spec

def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    if exp.kind != 'gate_study' or exp.live is not False or exp.holdout[0] != 'none':
        raise SystemExit(f'{EXPERIMENT}: must be a gate_study with live = false and no holdout')
    f = exp.fixed
    return {'targets': sorted(exp.universe), 'seed': int(f['seed']), 'reps': int(f['reps']),
            'mean_block': float(f['mean_block']), 'min_common_points': int(f['min_common_points']),
            'merge_start_days': int(f['merge_start_days']), 'alpha': float(f['alpha'])}


# ---------------------------------------------------------------- what counts as a look

def window_key(window) -> str:
    start, end = (list(window) + [None, None])[:2] if isinstance(window, (list, tuple)) else (None, None)
    return f"{start or '?'}..{end or 'open'}"


def family(name: str, strategy: str | None, experiments_dir: Path, seen: tuple = ()) -> str:
    """The toml's strategy; vol_managed as its [fixed] base; a trial_family as its first entry's family."""
    path = experiments_dir / f'{name}.toml'
    if not path.exists():
        return strategy or name
    raw = tomllib.loads(path.read_text(encoding='utf-8'))
    fam = raw.get('trial_family') or []
    first = fam[0] if fam and isinstance(fam[0], str) else ''
    if first and not first.startswith('campaign:') and first not in seen + (name,):
        return family(first, None, experiments_dir, seen + (name,))
    s = raw.get('strategy') or strategy or name
    if s == 'vol_managed':
        s = (raw.get('fixed') or {}).get('base') or s
    return s


def load_looks(results_dir: Path, experiments_dir: Path) -> tuple[list[dict], list[dict]]:
    """(scored looks, listed-only looks) from every results file's current holdout."""
    scored, listed, names = [], [], set()
    for path in sorted(results_dir.glob('*.json')):
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        h = doc.get('holdout') if isinstance(doc, dict) else None
        name = doc.get('experiment') if isinstance(doc, dict) else None
        if not isinstance(h, dict) or not isinstance(name, str):
            continue
        if name in names:
            raise ValueError(f'{name}: two results files hold its holdout')
        names.add(name)
        stress = h.get('stress') if isinstance(h.get('stress'), dict) else {}
        eq = h.get('equity')
        if stress.get('start') and isinstance(eq, list) and len(eq) >= 3:
            prev = [p for p in doc.get('previous_holdouts') or [] if isinstance(p, dict)]
            same = sum(1 for p in prev if p.get('config') == h.get('config'))
            window = doc.get('holdout_window') or [stress.get('start'), stress.get('end')]
            scored.append({'experiment': name, 'file': path.name, 'window': window_key(window),
                           'start': str(window[0]), 'family': family(name, doc.get('strategy'), experiments_dir),
                           'holdout_at': h.get('at'), 'equity': eq, 'relooks_same_config': same,
                           'extra_looks': len(prev) - same, 'recorded_sharpe': stress.get('sharpe'),
                           'recorded_excess_sharpe': (stress.get('excess') or {}).get('sharpe')})
        elif h.get('looks'):
            listed.append({'experiment': name, 'file': path.name, 'holdout_at': h.get('at'), 'looks': h.get('looks'),
                           'reason': 'no stored holdout equity series: not on a comparable Sharpe series'})
    return scored, listed


# ---------------------------------------------------------------- returns over T-bills

def levels(equity: list) -> pd.Series:
    s = pd.Series([float(v) for _, v in equity], index=pd.to_datetime([d for d, _ in equity]))
    return s[~s.index.duplicated(keep='last')].sort_index()


def excess(lv: pd.Series, tbill: pd.Series) -> pd.Series:
    """Returns between consecutive points of ``lv`` minus cash: the yield on or before each interval's start x
    calendar days / 365. Indexed by the interval's end date."""
    starts, ends = lv.index[:-1], lv.index[1:]
    y = tbill.dropna().sort_index()
    y = y.reindex(y.index.union(starts)).ffill().reindex(starts)
    if y.isna().any():
        raise ValueError(f'no T-bill yield on or before {starts[y.isna().to_numpy()][0].date()}')
    days = np.asarray((ends - starts).days, dtype=float)
    r = lv.to_numpy()[1:] / lv.to_numpy()[:-1] - 1
    return pd.Series(r - y.to_numpy() * days / 365, index=ends)


def years_of(lv: pd.Series) -> float:
    return (lv.index[-1] - lv.index[0]).days / 365.25


def sharpe_t(x: pd.Series, years: float) -> tuple[float, float]:
    """(annualized Sharpe, t) of interval returns over ``years``; zeros for a flat series."""
    sd = float(x.std(ddof=1))
    if not sd > 0 or years <= 0:
        return 0.0, 0.0
    sr = float(x.mean()) / sd
    return sr * math.sqrt(len(x) / years), sr * math.sqrt(len(x))


# ---------------------------------------------------------------- the statistics

def hurdle(n: int | None, sigma: float | None) -> float | None:
    """Expected best annualized Sharpe of ``n`` zero-skill trials whose Sharpes have sd ``sigma``."""
    if n is None or sigma is None:
        return None
    return sigma * stats.expected_max_z(int(n))


def effective_n(x: np.ndarray) -> float:
    """Participation ratio of the columns' correlation matrix: K^2 / sum rho_ij^2 (K independent, 1 identical)."""
    k = x.shape[1]
    if k < 2:
        return float(k)
    c = np.corrcoef(x, rowvar=False)
    return float(k * k / np.sum(c * c))


def reality_check(x: np.ndarray, reps: int, mean_block: float, seed_seq: np.random.SeedSequence) -> dict:
    """White (2000) RC p and Hansen (2005) SPA p of 'no column has a positive mean', stationary bootstrap."""
    n = x.shape[0]
    rc_seq, spa_seq = seed_seq.spawn(2)
    idx = stats.stationary_bootstrap_indices(n, n, reps, mean_block, np.random.default_rng(rc_seq))
    boot = stats.bootstrap_means(x, idx)
    m = x.mean(axis=0)
    v = math.sqrt(n) * float(m.max())
    vb = math.sqrt(n) * (boot - m).max(axis=1)
    spa = stats.spa(x, reps, mean_block, rng=np.random.default_rng(spa_seq))
    sd = x.std(axis=0, ddof=1)
    tstat = np.divide(m, sd, out=np.zeros_like(m), where=sd > 0)
    return {'rc_stat': round(v, 6), 'rc_p': float(np.mean(vb >= v)), 'spa_stat': round(spa['stat'], 6),
            'spa_p': spa['p_consistent'], 'spa_p_lower': spa['p_lower'], 'spa_p_upper': spa['p_upper'],
            'best': int(np.argmax(tstat))}


def _r(v, nd: int = 4):
    return None if v is None else round(float(v), nd)


def analyse(key: str, looks: list[dict], tbill: pd.Series, cfg: dict, seed_seq: np.random.SeedSequence) -> dict:
    """One window: counts, each look's Sharpe over T-bills, the hurdle bracket and the reality check."""
    rows, series = [], {}
    for lk in looks:
        lv = levels(lk['equity'])
        series[lk['experiment']] = lv
        yrs = years_of(lv)
        sr, t = sharpe_t(excess(lv, tbill), yrs)
        rows.append({'experiment': lk['experiment'], 'family': lk['family'], 'years': round(yrs, 3),
                     'points': len(lv), 'sharpe_excess': round(sr, 4), 't': round(t, 4),
                     'p_one_sided': float(stats.one_sided_p(t)[0]), 'recorded_sharpe': lk['recorded_sharpe'],
                     'recorded_excess_sharpe': lk['recorded_excess_sharpe'],
                     'relooks_same_config': lk['relooks_same_config'], 'extra_looks': lk['extra_looks']})
    _, holm_adj = stats.holm([r['p_one_sided'] for r in rows], cfg['alpha'])
    for r, p in zip(rows, holm_adj):
        r['holm_p'] = round(float(p), 6)
    n_looks = len(looks) + sum(lk['extra_looks'] for lk in looks)
    families = sorted({lk['family'] for lk in looks})
    years = statistics.median(r['years'] for r in rows)
    sharpes = [r['sharpe_excess'] for r in rows]
    sigma = {'theory': 1 / math.sqrt(years), 'empirical': statistics.stdev(sharpes) if len(sharpes) >= 2 else None}

    common = sorted(set.intersection(*(set(lv.index) for lv in series.values())))
    boot = {'common_points': len(common), 'series': len(series)}
    neff = None
    if len(common) >= cfg['min_common_points']:
        cols = {name: excess(lv.loc[common], tbill) for name, lv in series.items()}
        frame = pd.DataFrame(cols)
        frame = frame.loc[:, frame.std(ddof=1) > 0]
        x = frame.to_numpy(dtype=float)
        neff = effective_n(x) if x.shape[1] >= 2 else None
        rc = reality_check(x, cfg['reps'], cfg['mean_block'], seed_seq)
        boot.update(rc, best=str(frame.columns[rc['best']]), used=int(x.shape[1]),
                    mean_abs_corr=(_r(np.abs(np.corrcoef(x, rowvar=False))[np.triu_indices(x.shape[1], 1)].mean())
                                   if x.shape[1] >= 2 else None))
    else:
        boot['reason'] = f"fewer than {cfg['min_common_points']} common stored dates"
    bracket = {'families': len(families), 'effective_n': (max(1, round(neff)) if neff is not None else None),
               'looks': n_looks}
    hurdles = {label: {'n': n, **{s: _r(hurdle(n, v)) for s, v in sigma.items()}} for label, n in bracket.items()}
    return {'window': key, 'looks': n_looks, 'experiments': len(looks), 'families': families,
            'relooks_counted_once': sum(lk['relooks_same_config'] for lk in looks), 'years': round(years, 3),
            'sigma': {k: _r(v) for k, v in sigma.items()}, 'effective_n': _r(neff, 3), 'hurdles': hurdles,
            'primary_hurdle': hurdles['looks']['theory'], 'bootstrap': boot,
            'rows': sorted(rows, key=lambda r: -r['sharpe_excess'])}


def merged_groups(windows: dict[str, list[dict]], days: int) -> list[list[str]]:
    """Window keys whose start dates lie within ``days`` of the group's first (only groups of two or more)."""
    def start(k):
        s = k.split('..')[0]
        return pd.Timestamp(s) if s != '?' else None
    keys = sorted((k for k in windows if start(k) is not None), key=lambda k: (start(k), k))
    groups, cur = [], []
    for k in keys:
        if cur and (start(k) - start(cur[0])).days > days:
            groups.append(cur)
            cur = []
        cur.append(k)
    if cur:
        groups.append(cur)
    return [g for g in groups if len(g) > 1]


def run(cfg: dict, results_dir: Path, experiments_dir: Path, board_path: Path, tbill: pd.Series) -> dict:
    scored, listed = load_looks(results_dir, experiments_dir)
    windows: dict[str, list[dict]] = {}
    for lk in scored:
        windows.setdefault(lk['window'], []).append(lk)
    root = np.random.SeedSequence(cfg['seed'])
    keys = sorted(windows)
    seqs = dict(zip(keys, root.spawn(len(keys))))
    out = {k: analyse(k, windows[k], tbill, cfg, seqs[k]) for k in keys}
    merged = []
    for i, group in enumerate(merged_groups(windows, cfg['merge_start_days'])):
        looks = [lk for k in group for lk in windows[k]]
        name = ' + '.join(group)
        merged.append(analyse(name, looks, tbill, cfg, np.random.SeedSequence([cfg['seed'], 1, i])) | {'from': group})

    total_looks = sum(w['looks'] for w in out.values())
    all_families = sorted({lk['family'] for lk in scored})
    desk = {'looks': total_looks, 'families': len(all_families), 'experiments': len(scored),
            'relooks_counted_once': sum(w['relooks_counted_once'] for w in out.values()),
            'listed_not_scored': len(listed)}

    board = json.loads(board_path.read_text(encoding='utf-8'))
    verdicts = {e.get('experiment'): e.get('verdict') for e in board.get('experiments') or [] if isinstance(e, dict)}
    qualified = sorted(n for n, v in verdicts.items() if v in QUALIFIED)
    by_name = {lk['experiment']: lk for lk in scored}
    covered = [n for n in qualified if n in by_name]
    if covered != cfg['targets']:
        raise SystemExit(f'{EXPERIMENT}: the PASS/INCUBATE looks on the board are {covered}, the spec names '
                         f"{cfg['targets']}; the spec is out of date")
    targets = {}
    for name in covered:
        lk, w = by_name[name], out[by_name[name]['window']]
        row = next(r for r in w['rows'] if r['experiment'] == name)
        desk_h = {label: {'n': n, **{s: _r(hurdle(n, v)) for s, v in w['sigma'].items()}}
                  for label, n in (('families', desk['families']), ('looks', total_looks))}
        grid = [v for h in list(w['hurdles'].values()) + list(desk_h.values())
                for s, v in h.items() if s != 'n' and v is not None]
        grp = next((m for m in merged if lk['window'] in m['from']), None)
        targets[name] = {
            'verdict': verdicts[name], 'window': lk['window'], 'holdout_at': lk['holdout_at'],
            'sharpe_excess': row['sharpe_excess'], 'recorded_excess_sharpe': row['recorded_excess_sharpe'],
            'recorded_sharpe': row['recorded_sharpe'], 't': row['t'], 'holm_p': row['holm_p'],
            'looks': w['looks'], 'families': len(w['families']), 'effective_n': w['effective_n'],
            'hurdle': w['primary_hurdle'], 'hurdle_range': [min(grid), max(grid)], 'hurdles': w['hurdles'],
            'desk_wide': desk_h, 'merged_hurdle': grp['primary_hurdle'] if grp else None,
            'clears': row['sharpe_excess'] > w['primary_hurdle'], 'clears_all': row['sharpe_excess'] > max(grid),
            'rc_p': w['bootstrap'].get('rc_p'), 'spa_p': w['bootstrap'].get('spa_p'),
            'window_best': w['bootstrap'].get('best'),
        }
    not_covered = [{'experiment': n, 'verdict': verdicts[n], 'reason': 'no stored holdout equity series'}
                   for n in qualified if n not in by_name]
    return {'desk': desk, 'windows': list(out.values()), 'merged_windows': merged, 'targets': targets,
            'not_covered': not_covered, 'listed_looks': listed,
            'tbill': {'first': str(tbill.dropna().index.min().date()), 'last': str(tbill.dropna().index.max().date())}}


# ---------------------------------------------------------------- the board field

def board_targets(path: Path | None = None) -> dict:
    """The saved targets (empty when the study has not run or its file is unreadable)."""
    path = RESULTS / FILE if path is None else path
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    t = doc.get('targets') if isinstance(doc, dict) else None
    return t if isinstance(t, dict) else {}


def board_field(name: str, verdict: str | None, holdout_at: str | None, targets: dict) -> dict | None:
    """The leaderboard's ``luck_hurdle`` for a PASS or INCUBATE row; None for every other row.

    Report-only (#2797, #2918): the window hurdle (``hurdle``, N = the window's looks) and the desk-wide hurdle
    (``desk_wide_hurdle``, N = every look the desk has made, on the target's window length), both theory sigma and
    read from the saved ``targets``; ``source`` names the file. Nothing reads either for a verdict."""
    if verdict not in QUALIFIED:
        return None
    t = targets.get(name)
    if not isinstance(t, dict):
        return {'reason': f'not computed: python -m lab.research.studies.{STUDY} writes lab/results/{FILE}'}
    if t.get('holdout_at') != holdout_at:
        return {'reason': f'stale: the holdout changed since lab/results/{FILE} was written'}
    out = {k: t.get(k) for k in ('window', 'sharpe_excess', 'hurdle', 'hurdle_range', 'looks', 'families',
                                 'effective_n', 'clears', 'rc_p', 'spa_p')}
    wide_all = t.get('desk_wide')
    desk = (wide_all.get('looks') if isinstance(wide_all, dict) else None) or {}
    wide, sr = desk.get('theory'), t.get('sharpe_excess')
    out.update(desk_wide_hurdle=wide, desk_wide_looks=desk.get('n'),
               clears_desk_wide=(sr > wide) if isinstance(sr, (int, float)) and isinstance(wide, (int, float)) else None,
               source=f'lab/results/{FILE}')
    return out


# ---------------------------------------------------------------- output

def _f(v, nd: int = 2) -> str:
    return '—' if v is None else f'{v:.{nd}f}'


def write_markdown(res: dict, path: Path) -> None:
    d = res['desk']
    lines = ['# Desk-level reality check (E2, #2797)', '', f"**{res['summary']['verdict_reason']}**", '',
             f"{d['experiments']} experiments with a stored holdout series, {d['looks']} looks counted "
             f"({d['relooks_counted_once']} same-config DATA_VERSION re-looks counted once), {d['families']} "
             f"families; {d['listed_not_scored']} holdouts without an equity series listed, not scored. Sharpes are "
             'over T-bills (^IRX) on the stored equity points. Hurdle = expected best Sharpe of N zero-skill trials '
             '(Bailey & López de Prado 2014); RC = White (2000), SPA = Hansen (2005) consistent p; stationary '
             f"bootstrap, {res['spec']['reps']} reps, mean block {res['spec']['mean_block']:g}, seed "
             f"{res['spec']['seed']}.", '', '## Windows', '',
             '| window | looks | families | eff. N | years | sigma theory / emp. | hurdle at families | at eff. N | '
             'at looks | best | RC p | SPA p |', '|---|---:|---:|---:|---:|---|---|---|---|---|---:|---:|']
    for w in res['windows'] + res['merged_windows']:
        h, b = w['hurdles'], w['bootstrap']
        cell = lambda k: f"{_f(h[k]['theory'])} / {_f(h[k]['empirical'])}" if h[k]['n'] is not None else '—'
        lines.append(f"| {w['window']} | {w['looks']} | {len(w['families'])} | {_f(w['effective_n'], 1)} | "
                     f"{w['years']:.1f} | {_f(w['sigma']['theory'])} / {_f(w['sigma']['empirical'])} | "
                     f"{cell('families')} | {cell('effective_n')} | {cell('looks')} | {b.get('best', '—')} | "
                     f"{_f(b.get('rc_p'), 3)} | {_f(b.get('spa_p'), 3)} |")
    lines += ['', '## PASS and INCUBATE against their window', '',
              '| experiment | verdict | window | Sharpe over T-bills (recorded daily) | hurdle (looks, theory) | '
              'range | desk-wide at looks | clears | Holm p |', '|---|---|---|---|---:|---|---:|---|---:|']
    for name, t in res['targets'].items():
        lines.append(f"| {name} | {t['verdict']} | {t['window']} | {_f(t['sharpe_excess'])} "
                     f"({_f(t['recorded_excess_sharpe'])}) | {_f(t['hurdle'])} | {_f(t['hurdle_range'][0])}–"
                     f"{_f(t['hurdle_range'][1])} | {_f(t['desk_wide']['looks']['theory'])} | "
                     f"{'yes' if t['clears'] else '**no**'} | {_f(t['holm_p'], 3)} |")
    lines += [f"- {n['experiment']} ({n['verdict']}): not covered, {n['reason']}" for n in res['not_covered']]
    lines += ['', '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


CAVEATS = [
    'Sharpes come from the stored equity points (about 400 per look, every 2 to 6 sessions), not the daily series; '
    'the recorded daily Sharpe over T-bills is shown beside where the results file has one.',
    'Cash is the ^IRX yield on the interval start x calendar days / 365, an approximation good to a few basis points '
    'a year.',
    'Effective N is the participation ratio of the aligned series\' correlation matrix; it counts correlated looks as '
    'fewer, it is not a cluster count, and it is rounded when used as N.',
    'The empirical sigma includes any true dispersion of skill across looks; the theory sigma assumes none.',
    'A window with one look has a hurdle of 0 at N = 1; its desk-wide hurdle is the relevant one.',
    'Development-only trials never looked at a holdout and are not counted here; the gate deflates them in each '
    'experiment\'s DSR.',
    'Harvey & Liu (2015) is not implemented: only a secondary summary of it was read (see the toml notes).',
]


def summary(targets: dict) -> dict:
    """Which targets sit at or below their window's hurdle (N = looks, theory sigma) and the desk-wide one."""
    below = [n for n, t in targets.items() if not t['clears']]
    desk = [n for n, t in targets.items() if not t['sharpe_excess'] > t['desk_wide']['looks']['theory']]
    reason = (f'{len(targets)} PASS/INCUBATE looks checked: {len(below)} at or below the best Sharpe expected by '
              f"luck from their window's looks ({', '.join(below) or 'none'}); {len(desk)} at or below the desk-wide "
              f"one ({', '.join(desk) or 'none'}). Report-only: no verdict, bar or cap changes.")
    return {'verdict_reason': reason, 'below_window': below, 'below_desk_wide': desk}


def main(argv=None) -> None:
    argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}').parse_args(argv)
    from lab.research import cash_hurdle

    cfg = spec()
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    tbill = cash_hurdle.tbill()
    board_path = RESULTS / 'leaderboard.json'
    res = run(cfg, RESULTS, EXPERIMENTS, board_path, tbill)
    files = sorted(p.name for p in RESULTS.glob('*.json') if p.name not in (FILE, 'leaderboard.json'))
    loaded = {'results': {n: RESULTS / n for n in files}, 'board': board_path, 'tbill': tbill}
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'run_at': at, 'kind': 'gate_study', 'verdict': 'diagnostic',
           'data_version': data.DATA_VERSION, 'spec': cfg, 'summary': summary(res['targets']), **res,
           'caveats': CAVEATS}
    registry.append_trials([{
        'experiment': EXPERIMENT, 'at': at, 'kind': 'gate_study',
        'config': {'window': w['window'], 'seed': cfg['seed'], 'reps': cfg['reps'], 'mean_block': cfg['mean_block']},
        'looks': w['looks'], 'families': len(w['families']), 'effective_n': w['effective_n'],
        'primary_hurdle': w['primary_hurdle'], 'rc_p': w['bootstrap'].get('rc_p'),
        'spa_p': w['bootstrap'].get('spa_p'), 'sr_per_period': None} for w in res['windows']],
        registry.input_fingerprint(loaded), provenance, path=TRIALS)
    (RESULTS / FILE).write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])


if __name__ == '__main__':
    main()

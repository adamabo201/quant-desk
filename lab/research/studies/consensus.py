"""The consensus experiments' study (#613): counted references and the dev report, development window only.

Both siblings' counted references and grids complete before either final report, so each report's family DSR reads
both experiments' trials (the family names both; both tomls pre-register this order). ``--report`` refuses until
every sibling has its manifest, develop rows after its references and a selection:

    python -m lab.research.studies.consensus --references consensus-etf-vote
    python -m lab.research.studies.consensus --references consensus-etf-vote-ls
    python -m lab develop consensus-etf-vote
    python -m lab develop consensus-etf-vote-ls
    python -m lab.research.studies.consensus --report consensus-etf-vote
    python -m lab.research.studies.consensus --report consensus-etf-vote-ls

``--references`` appends the pre-registered references (each vote alone and the mean vote; for the long/short
sibling, the short leg alone) to ``lab/results/trials.jsonl`` before develop, so the registry's DSR deflates by the
toml's N (8 and 3). They are trials, never selectable: they are not in the toml's grid, so ``Experiment.configs()``
never yields them and develop never selects one.

``--references`` also writes the frozen-input manifest ``lab/results/<experiment>.dev-manifest.json`` (Astra's red
team and RISK review of #644): the sha256 of the warmup + development price panel (every field's columns, index and
values; the index fixes ``_every``'s rebalance phase); the code identity (``code_sha256``: the bytes of the code
closure and both tomls, ``PINNED_FILES``, and of every other lab module the process loaded, by the file Python loaded
it from; a closure module loaded from any other file is refused); the effective runtime (``runtime_identity``: Python,
platform, numpy and its BLAS/LAPACK build, pandas and the other third-party modules on the path); the reference rows it
appended; and each reference's full daily return series (``series_sha256``, unrounded). ``--report`` recomputes that
identity and refuses before any write when it differs, when a lab module is loaded during the report, or when the
registry dispatches the strategy outside the closure. It recomputes every reference and refuses unless each saved
reference row equals its recomputation and each full return series its frozen hash. develop (lab.research.registry) appends
its rows after the manifest, so the report also refuses unless every row appended since is a grid config whose
recorded statistics equal their recomputation on the frozen inputs, and the state's trials, selection, dev stats and
dev DSR equal what those rows give. Changed inputs are a new evaluation: their runs append counted trials
(append-only).

``--report`` writes ``lab/results/<experiment>.dev-report.{json,md}``: registry dev DSR and family DSR
(``lab.research.studies.family``), the paired HAC t of the selected config against the mean vote, CPCV PBO over the grid, vote
diversity (pairwise agreement, Yule's Q), conditional hit rate and IC, and exposure, turnover and cost drag; then it
checks the pre-registered dev conditions. If one fails, the registry state records a dev FAIL with no holdout. If all
hold, the experiment stays DEVELOPED: its one holdout look still waits for OD1 (#611) and Astra's blind replication.
Its ``report_identity`` names what it evaluated: the manifest (panel, code, runtime, references), the develop rows,
every evaluated series' full returns (grid, references, comparators) and the family ledger the family DSR read (the
ordered distinct rows of every family experiment, both siblings included, their hash and the effective N). Its sha256
covers all of them, so a later change in the family gives a new identity; new family trials are never frozen out and
nothing is re-frozen. The dev decision is recorded once (pre-registered in both tomls): the state keeps the first
saved identity as ``dev_report_identity``, and a saved report under another identity is refused before any write, so
the first report, its verdict and its conditions stay and the changed evaluation is reviewed separately (a re-run
under the same identity rewrites the same decision).

Every price panel is cut at the dev end and checked (``check_dev_only``): nothing here reads a holdout row.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import itertools
import json
import math
import platform
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from lab.strategies import consensus as sc
from lab.research import metrics, registry
from lab.research.studies import cpcv_gate, family

EXPERIMENTS = ('consensus-etf-vote', 'consensus-etf-vote-ls')
REFERENCES = {  # pre-registered in each toml's notes; merged over the toml's [fixed]
    'consensus-etf-vote': ({'reference': 'V1'}, {'reference': 'V2'}, {'reference': 'V3'}, {'reference': 'V4'},
                           {'reference': 'mean'}),
    'consensus-etf-vote-ls': ({'reference': 'short_leg', 'short_rule': '4of4'},),
}
MEAN_VOTE = {'reference': 'mean', 'short_rule': sc.SHORT_NONE}  # consensus-etf-vote's counted mean-vote reference
LONG_SIDE = {'short_rule': sc.SHORT_NONE}  # the long/short sibling minus its shorts: consensus-etf-vote's counted 3of4
CPCV = {'n_folds': 10, 'n_test_folds': 2, 'purged_size': 5, 'embargo_size': 21}
BARS = {'dev_dsr': 0.90, 'family_dsr': 0.90, 'paired_t': 1.0, 'max_pbo': 0.5, 'short_leg_t': 1.0}
HORIZON = 21  # forward open-to-open rows for hit rate and IC, sampled on the non-overlapping rebalance rows
VOTE_KEYS = ('sma_window', 'mom_lookback', 'mom_skip', 'value_lookback', 'regime_threshold', 'regime_signs', 'vix',
             'vix3m')
STAT_KEYS = ('sharpe', 'cagr', 'vol', 'max_dd', 't_stat', 'avg_exposure', 'turnover_per_year', 'cost_drag_per_year',
             'avg_long', 'avg_short', 'borrow_drag_per_year', 'long_gross_per_year', 'short_gross_per_year')
ROOT = registry.LAB.parent  # the repository root; PINNED_FILES are relative to it
# The code closure: every lab file whose code runs in the study's processes, module bodies included (a module body
# runs on import and can rebind anything, so an imported module is code that runs): the package __init__ files, this
# study and what it imports (strategy, sizing helpers, simulation, borrow and execution, trial counting and selection,
# statistics, family DSR, CPCV scoring), the modules those import (lab.data.loaders and its receipts, lab.research.baselines, the
# strategy modules lab.strategies.library registers), GATE_LAZY and DATA_LAZY. Derived from a fresh process: CodeClosure in
# tests/test_consensus_study.py starts sys.monitoring before ``import lab``, runs references -> develop -> report for
# both experiments and fails unless the lab files that run and the lab modules loaded are this tuple less DATA_LAZY.
# ``code_sha256`` also hashes any other lab module a process has loaded, so the identity names all lab code that ran.
# DATA_LAZY is pinned whether or not a process loads it: a process that downloads runs it, one served from the cache
# does not, and both must give the same identity (RISK269 on #644: since the develop merge, every CBOE fetch, the
# VIX and VIX3M inputs included, imports lab.data.putcall to ask whether the name is a put/call series).
DATA_LAZY = ('lab/data/putcall.py', 'lab/calendars/__init__.py', 'lab/calendars/nyse.py',
             'lab/trading/safety.py')  # lab.data.loaders's price path, in functions
# GATE_LAZY: what registry.gate_problems imports in a function on every toml load. Since ADR 0040 was accepted
# (2026-11-24, #2933) it runs the spent-window rule; both consensus tomls are in its baseline, so it only reads that.
GATE_LAZY = ('lab/research/spent_windows.py',)
CODE_CLOSURE =('lab/__init__.py', 'lab/research/studies/__init__.py', 'lab/research/studies/consensus.py', 'lab/research/studies/family.py',
                'lab/research/studies/cpcv_gate.py', 'lab/research/__init__.py', 'lab/research/registry.py', 'lab/strategies/__init__.py', 'lab/strategies/library.py', 'lab/strategies/consensus.py',
                'lab/research/backtest.py', 'lab/trading/__init__.py', 'lab/trading/exits.py', 'lab/research/metrics.py', 'lab/research/baselines.py', 'lab/research/robustness.py', 'lab/research/lookahead.py',
                'lab/research/discovery/__init__.py', 'lab/research/discovery/stats.py', 'lab/data/__init__.py',
                'lab/data/loaders.py', 'lab/data/receipts.py', 'lab/paths.py', 'lab/strategies/breakout.py', 'lab/strategies/crypto.py',
                'lab/strategies/divergence.py', 'lab/strategies/factor.py', 'lab/strategies/funding.py',
                'lab/strategies/lowvol.py', 'lab/strategies/ls.py', 'lab/strategies/ml.py', 'lab/research/ml.py',
                'lab/strategies/news.py',
                'lab/strategies/optidx.py', 'lab/strategies/optsent.py', 'lab/strategies/pairs.py', 'lab/strategies/signals.py',
                'lab/strategies/volregime.py', 'lab/quant/__init__.py', 'lab/quant/realized.py',
                'lab/strategies/vrp.py') + GATE_LAZY + DATA_LAZY
SPEC_FILES = ('lab/experiments/consensus-etf-vote.toml', 'lab/experiments/consensus-etf-vote-ls.toml')
PINNED_FILES = CODE_CLOSURE + SPEC_FILES  # the code and spec bytes the dev manifest always pins
# The runtime identity's modules: the third-party code that runs on the path (CodeClosure checks the traced packages
# are among them) and pandas' optional accelerators, which pandas uses whenever they are installed (None: absent).
RUNTIME_MODULES = ('numpy', 'pandas', 'dateutil', 'six', 'pyarrow', 'bottleneck', 'numexpr')
PANDAS_OPTIONS = ('compute.use_bottleneck', 'compute.use_numexpr')


# ---------------------------------------------------------------- the development window only

def check_dev_only(exp: registry.Experiment, prices: dict) -> None:
    """Refuse any price row dated after the experiment's dev end."""
    end = pd.Timestamp(exp.dev[1])
    for field, frame in prices.items():
        if len(frame.index) and frame.index.max() > end:
            raise SystemExit(f'{exp.name}: {field} has rows after the dev end {exp.dev[1]} '
                             f'({frame.index.max().date()}); this study reads the development window only')


def dev_prices(exp: registry.Experiment, refresh: bool = False) -> dict:
    prices = {k: v.loc[:exp.dev[1]].copy() for k, v in exp.prices(refresh).items()}
    check_dev_only(exp, prices)
    return prices


def dev_net(exp: registry.Experiment, prices: dict, config: dict) -> tuple[pd.Series, pd.DataFrame]:
    """Stressed daily net returns of ``config`` on the dev window, and the backtest's daily frame."""
    check_dev_only(exp, prices)
    result = registry.simulate(exp, prices, config, exp.stress_cost_bps)
    return result.net.loc[exp.dev[0]:exp.dev[1]], result.daily


def label(config: dict) -> str:
    if config.get('reference'):
        return f"ref:{config['reference']}"
    short = config.get('short_rule', sc.SHORT_NONE)
    return config['rule'] + ('' if short == sc.SHORT_NONE else f'+short:{short}')


# ---------------------------------------------------------------- frozen inputs (the dev manifest)

def manifest_path(name: str) -> Path:
    return registry.RESULTS / f'{name}.dev-manifest.json'


def _float_bytes(values: np.ndarray) -> bytes:
    return np.where(np.isnan(values), np.nan, values + 0.0).astype('<f8').tobytes()  # one NaN, no -0.0


def panel_sha256(prices: dict) -> str:
    """The warmup + development panel's identity: per field (sorted), its columns, its index as nanoseconds (the
    ``_every`` rebalance phase counts rows from the first one) and its values as float64, NaNs included."""
    h = hashlib.sha256()
    for field in sorted(prices):
        frame = prices[field]
        idx = pd.DatetimeIndex(frame.index)
        h.update(json.dumps({'field': field, 'columns': [str(c) for c in frame.columns], 'rows': len(frame),
                             'index_name': frame.index.name, 'tz': str(idx.tz)}, sort_keys=True, default=str).encode())
        h.update(idx.as_unit('ns').asi8.astype('<i8').tobytes())
        h.update(_float_bytes(frame.to_numpy(dtype='float64', na_value=np.nan)))
    return h.hexdigest()


def series_sha256(r: pd.Series) -> str:
    """A daily return series' full identity, unrounded: its index as nanoseconds and its values as float64 (a recorded
    summary rounds to 6 decimals and a DSR to 4, so equal summaries do not show equal returns)."""
    h = hashlib.sha256()
    h.update(pd.DatetimeIndex(r.index).as_unit('ns').asi8.astype('<i8').tobytes())
    h.update(_float_bytes(r.to_numpy(dtype='float64', na_value=np.nan)))
    return h.hexdigest()


def module_name(rel: str) -> str:
    """The module a lab file defines: 'lab/research/studies/__init__.py' -> 'lab.research.studies', 'lab/data/loaders.py' -> 'lab.data.loaders'."""
    parts = Path(rel).with_suffix('').parts
    return '.'.join(parts[:-1] if parts[-1] == '__init__' else parts)


def loaded_lab_modules() -> dict[str, set]:
    """{module name: the files it was loaded from} for every lab module in sys.modules, named by its spec (the study
    run by ``python -m`` is ``__main__`` with the spec lab.research.studies.consensus); None for a module without a file."""
    out = {}
    for key, module in list(sys.modules.items()):
        name = getattr(getattr(module, '__spec__', None), 'name', None) or key
        if name == 'lab' or name.startswith('lab.'):
            out.setdefault(name, set()).add(getattr(module, '__file__', None))
    return out


def _file_sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:  # recorded, so a later read that works still differs
        return f'unreadable: {type(error).__name__}'


def code_sha256() -> tuple[dict[str, str], list[str]]:
    """The code identity and its problems. Identity: the sha256 of every PINNED_FILES file, and of every other lab
    module this process has loaded (its module body ran, so it could change a number) keyed by its module path
    ('lab/desk/regime.py') and hashed from the file Python loaded it from. Problems: a closure module loaded from a file
    other than its pinned one (a package or a copy that shadows it), or one module loaded from two files."""
    closure = {module_name(rel): rel for rel in CODE_CLOSURE}
    code = {rel: _file_sha256(ROOT / rel) for rel in PINNED_FILES}
    problems = []
    for name, files in sorted(loaded_lab_modules().items()):
        if len(files) > 1:
            problems.append(f'{name} is loaded from {len(files)} files ({", ".join(sorted(map(str, files)))})')
        for file in sorted(files, key=str):
            if name in closure:
                pinned = (ROOT / closure[name]).resolve()
                if file is None or Path(file).resolve() != pinned:
                    problems.append(f'{name} is loaded from {file}, not the pinned {closure[name]}')
            elif file is not None:  # a namespace package has no file and no code
                path = Path(file)
                base = name.replace('.', '/')
                code[f'{base}/__init__{path.suffix}' if path.stem == '__init__' else f'{base}{path.suffix}'] = \
                    _file_sha256(path)
    return code, problems


def _module_version(name: str) -> str | None:
    """The imported module's own version (what this process runs, not package metadata); None if not installed."""
    try:
        return str(getattr(importlib.import_module(name), '__version__', 'unknown'))
    except ImportError:
        return None


def _numpy_build() -> dict:
    """numpy's BLAS/LAPACK (np.dot's library, e.g. the macOS Accelerate behind the HAC t) and SIMD dispatch."""
    try:
        config = np.show_config(mode='dicts')
        deps = config['Build Dependencies']
        return {**{f'{lib}{key}': deps[lib].get(field) for lib in ('blas', 'lapack')
                   for key, field in (('', 'name'), ('_version', 'version'))},
                'simd': config.get('SIMD Extensions')}
    except Exception as error:  # recorded, so a change still differs
        return {'unavailable': type(error).__name__}


def runtime_identity() -> dict:
    """The effective runtime that computes every number on this path: the interpreter, the platform (OS release and
    machine: Accelerate ships with macOS), numpy's build, the versions of RUNTIME_MODULES as imported, and the pandas
    options that switch its accelerators."""
    return {'python': f'{platform.python_implementation()} {platform.python_version()}',
            'platform': platform.platform(), 'modules': {name: _module_version(name) for name in RUNTIME_MODULES},
            'numpy_build': _numpy_build(), 'pandas_options': {o: pd.get_option(o) for o in PANDAS_OPTIONS}}


def dispatch_problem(exp: registry.Experiment) -> str | None:
    """The registry must run this experiment's strategy from the pinned module, executed at the next open; another
    module registering the same name would run code outside the closure."""
    if (registry.STRATEGIES.get(exp.strategy) is not sc.consensus_vote
            or registry.EXECUTION.get(exp.strategy) != 'next_open'):
        return f'the registry dispatches {exp.strategy!r} to code outside the pinned closure'
    return None


def _flat(d: dict, prefix: str = '') -> dict:
    out = {}
    for k, v in d.items():
        out.update(_flat(v, f'{prefix}{k}.') if isinstance(v, dict) else {f'{prefix}{k}': v})
    return out


def experiment_rows(name: str) -> list[dict]:
    """Every row of the experiment in trials.jsonl, in file order (whether or not it counts as a distinct trial)."""
    return [row for row in registry._trial_rows() if row.get('experiment') == name]


def rows_sha256(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def identity_sha256(parts: dict) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def manifest_parts(panel: str, code: dict, runtime: dict, reference_rows: str, reference_returns: dict) -> dict:
    """What the manifest's identity covers."""
    return {'panel': panel, 'code': code, 'runtime': runtime, 'reference_rows': reference_rows,
            'reference_returns': reference_returns}


def _same(a, b) -> bool:
    """Equal once written as JSON: what trials.jsonl and the state file hold (NaN matches NaN)."""
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def code_changes(frozen: dict, now: tuple[dict, list] | None = None) -> list[str]:
    """What differs between the frozen code identity and this process's (``now``, else ``code_sha256()``), with its
    problems: a changed file, a lab module loaded that was not frozen (or frozen and not loaded), a shadowed module."""
    code, problems = code_sha256() if now is None else now
    return problems + [rel + ('' if rel in code and rel in frozen else
                              ' (loaded now, not frozen)' if rel in code else ' (frozen, not loaded now)')
                       for rel in sorted(set(code) | set(frozen)) if code.get(rel) != frozen.get(rel)]


def _refuse(name: str, path: Path, written_at, changed: list[str]) -> None:
    raise SystemExit(f'{name}: refusing the dev report; changed since --references froze the inputs in {path.name} '
                     f'({written_at}): {"; ".join(changed)}. Nothing was written. Changed inputs are a new '
                     'evaluation: its runs append counted trials (trials.jsonl is append-only; #613, #644).')


def verify_frozen_inputs(name: str, prices: dict) -> dict:
    """The manifest, if the panel, the code identity (``code_sha256``: closure, spec and every loaded lab module), the
    runtime and the reference rows are the ones --references froze and the registry dispatches the strategy to the
    pinned module; otherwise SystemExit."""
    path = manifest_path(name)
    if not path.exists():
        raise SystemExit(f'{name}: no dev manifest {path.name}; --references writes it before develop and the report '
                         'reads only the inputs it froze. Nothing was written.')
    m = json.loads(path.read_text())
    rows = experiment_rows(name)
    n = m['trials']['reference_rows']
    panel, runtime, refs, now = panel_sha256(prices), runtime_identity(), rows_sha256(rows[:n]), code_sha256()
    code, changed = now[0], []
    if panel != m['panel']['sha256']:
        changed.append('the warmup + development price panel (values, columns or index)')
    changed += code_changes(m['code'], now)
    then, now = _flat(m['runtime']), _flat(runtime)
    changed += [f'the runtime {k} ({then.get(k)!r} then, {now.get(k)!r} now)' for k in sorted(set(then) | set(now))
                if not _same(then.get(k), now.get(k))]
    problem = dispatch_problem(registry.Experiment.load(name))
    if problem:
        changed.append(problem)
    if len(rows) < n or refs != m['trials']['sha256']:
        changed.append('the reference trial rows')
    parts = manifest_parts(panel, code, runtime, refs, m['trials']['returns_sha256'])
    if changed or identity_sha256(parts) != m['identity_sha256']:
        _refuse(name, path, m.get('written_at'), changed or ['the manifest identity'])
    return m


def _by_config(configs: dict) -> dict[str, str]:
    return {json.dumps(c, sort_keys=True, default=str): k for k, c in configs.items()}


def verify_reference_rows(name: str, manifest: dict, refs: dict, summaries: dict, nets: dict) -> list[dict]:
    """The counted reference rows, if each equals its recomputation on the frozen inputs (``summaries``) and each
    reference's full daily returns (``nets``) hash to what --references froze; otherwise SystemExit."""
    rows = experiment_rows(name)[:manifest['trials']['reference_rows']]
    frozen = manifest['trials']['returns_sha256']
    by_config = _by_config(refs)
    changed = []
    if [by_config.get(json.dumps(row.get('config'), sort_keys=True, default=str)) for row in rows] != list(refs):
        changed.append('the reference rows (not the pre-registered references, in order)')
    for row in rows:
        key = by_config.get(json.dumps(row.get('config'), sort_keys=True, default=str))
        # The registry's stamp (TRIAL_STAMP, #2181) is provenance, not a statistic the references recompute.
        recorded = {k: v for k, v in row.items() if k not in ('experiment', 'at', 'config', 'kind', *registry.TRIAL_STAMP)}
        if key is None or not _same(recorded, summaries[key]):
            changed.append(f"the reference row {key or 'outside the references'} at {row.get('at')}")
    changed += [f'the full daily returns of {key}' for key in refs
                if frozen.get(key) != series_sha256(nets[key])]
    if changed:
        _refuse(name, manifest_path(name), manifest.get('written_at'), changed)
    return rows


def verify_develop_rows(name: str, exp: registry.Experiment, state: dict, manifest: dict, grid: dict,
                        summaries: dict, nets: dict) -> list[dict]:
    """develop (lab.research.registry) appends its rows after the manifest. SystemExit unless each of them is a grid config
    whose recorded statistics equal the recomputation on the frozen inputs (``summaries``, ``nets``), and the state's
    trials, selection, dev stats and dev DSR are what those rows give. Returns the develop rows."""
    rows = experiment_rows(name)[manifest['trials']['reference_rows']:]
    by_config = _by_config(grid)
    changed = []
    if not rows:
        changed.append('develop rows (none appended since the manifest)')
    for row in rows:
        key = by_config.get(json.dumps(row.get('config'), sort_keys=True, default=str))
        recorded = {k: v for k, v in row.items()
                    if k not in ('experiment', 'at', 'config', *registry.TRIAL_STAMP, *registry.TRIAL_DIAGNOSTICS)}
        if key is None or not _same(recorded, summaries[key]):
            changed.append(f"the develop row {key or 'outside the grid'} at {row.get('at')}")
    best = max(grid, key=lambda k: summaries[k]['sharpe'])  # develop's choice: the first best Sharpe in grid order
    # the deflation develop recorded in the state: own trials for a state saved before #2244 (no 'deflation' block)
    deflate = registry.dev_deflation(exp, state, recorded=True)
    if deflate['basis'] != 'raw' or registry.dsr_basis(exp) != 'raw':  # ADR 0042 A: this recomputes raw returns only
        changed.append("the state's DSR basis (over T-bills, ADR 0042 A; this check recomputes raw returns only)")
    expect = {'trials': deflate['trials'], 'selected': grid[best], 'dev_stats': summaries[best],
              'dev_dsr': round(metrics.dsr(nets[best], deflate['srs'], **deflate['args']), 4)}
    changed += [f"the state's {k}" for k, v in expect.items() if not _same(state.get(k), v)]
    if changed:
        _refuse(name, manifest_path(name), manifest.get('written_at'), changed)
    return rows


def report_identity(manifest: dict, develop_rows: list[dict], nets: dict, ledger: dict) -> dict:
    """What a dev report evaluated, and its sha256 over the rest of this block: the manifest's identity, panel, code,
    runtime and reference rows; the develop rows; every evaluated series' full daily returns; and the family ledger
    snapshot the family DSR read (``family.ledger_snapshot``: ordered rows, their hash, the effective N)."""
    block = {'manifest_identity_sha256': manifest['identity_sha256'], 'panel_sha256': manifest['panel']['sha256'],
             'code': manifest['code'], 'runtime': manifest['runtime'],
             'reference_rows_sha256': manifest['trials']['sha256'], 'develop_rows_sha256': rows_sha256(develop_rows),
             'returns_sha256': {k: series_sha256(v) for k, v in nets.items()}, 'family_ledger': ledger}
    return {'sha256': identity_sha256(block), **block}


def unfinished_siblings() -> list[str]:
    """The consensus experiments (``family.CONSENSUS``, both siblings) that have not finished --references and develop:
    no dev manifest, or no develop row after their reference rows, or no selection. Both finish before either report
    (pre-registered), so each family DSR reads both experiments' trials."""
    out = []
    for sibling in family.CONSENSUS:
        path = manifest_path(sibling)
        if not path.exists():
            out.append(f'{sibling} has no dev manifest {path.name} (--references)')
            continue
        frozen = json.loads(path.read_text())['trials']['reference_rows']
        if len(experiment_rows(sibling)) <= frozen or 'selected' not in registry.load_state(sibling):
            out.append(f'{sibling} has no develop rows after its references (develop)')
    return out


def report_path(name: str, suffix: str = 'json') -> Path:
    return registry.RESULTS / f'{name}.dev-report.{suffix}'


def saved_identities(name: str, state: dict) -> dict[str, str | None]:
    """The identities of a dev report already saved: the state's ``dev_report_identity`` and the saved report's. A
    state with dev conditions but no identity, or a report without one, counts as a saved report of unknown inputs."""
    out = {}
    if 'dev_report_identity' in state or 'dev_conditions' in state:
        out['state'] = state.get('dev_report_identity')
    if report_path(name).exists():
        try:
            out['report'] = json.loads(report_path(name).read_text())['report_identity']['sha256']
        except (ValueError, KeyError, TypeError):
            out['report'] = None
    return out


def _identity_diff(name: str, identity: dict) -> list[str]:
    """Which parts of the saved report's identity differ from ``identity`` (the family ledger with its N)."""
    try:
        saved = json.loads(report_path(name).read_text())['report_identity']
    except (OSError, ValueError, KeyError, TypeError):
        return ['the saved report has no readable identity']
    out = []
    for k in sorted((set(saved) | set(identity)) - {'sha256'}):
        if not _same(saved.get(k), identity.get(k)):
            out.append(f"the family ledger (N {(saved.get(k) or {}).get('n')} then, {identity[k]['n']} now)"
                       if k == 'family_ledger' and k in identity else k)
    return out


# ---------------------------------------------------------------- references (counted, never selectable)

def reference_configs(name: str) -> list[dict]:
    if name not in REFERENCES:
        raise SystemExit(f'{name}: not a consensus experiment ({", ".join(EXPERIMENTS)})')
    fixed = registry.Experiment.load(name).fixed
    return [{**fixed, **ref} for ref in REFERENCES[name]]


def append_references(name: str, prices: dict | None = None) -> list[dict]:
    """Append the references' dev trials, once and before develop, then write the dev manifest of the inputs they
    were computed on (``verify_frozen_inputs``). The code identity is taken after the references ran, so a lab module
    they loaded is in it; a closure module loaded from another file refuses before anything is appended."""
    configs = reference_configs(name)
    exp = registry.Experiment.load(name)
    rows = registry.trial_rows(name)
    if any((row.get('config') or {}).get('reference') for row in rows):
        raise SystemExit(f'{name}: references already appended')
    if rows or registry.load_state(name).get('selected'):
        raise SystemExit(f'{name}: develop already ran; references are appended before develop (#613)')
    problems = [p for p in [dispatch_problem(exp)] if p] + code_sha256()[1]
    if problems:
        raise SystemExit(f'{name}: {"; ".join(problems)}; nothing appended')
    start = registry._checkout_provenance()  # before the inputs load, as develop pins its commit
    prices = dev_prices(exp) if prices is None else prices
    panel, runtime = panel_sha256(prices), runtime_identity()
    out, returns = [], {}
    for config in configs:
        r, daily = dev_net(exp, prices, config)
        returns[label(config)] = series_sha256(r)
        out.append({'experiment': name, 'at': registry._now(), 'kind': 'reference', 'config': config,
                    **metrics.summary(r, daily)})
    code, problems = code_sha256()  # after the references ran
    if problems:
        raise SystemExit(f'{name}: {"; ".join(problems)}; nothing appended')
    # Through the registry's stamper (#1939, #2099): each row carries data_fingerprint, code_commit and
    # input_provenance like every develop row, so an identical re-run is not counted twice (#2181).
    out = registry.append_trials(out, registry.input_fingerprint(prices, through=exp.dev[1]), start)
    refs = rows_sha256(experiment_rows(name))  # as read back: exactly the rows just appended
    close = prices['close']
    manifest = {
        'experiment': name, 'issue': 613, 'written_at': registry._now(),
        'written_by': 'python -m lab.studies.consensus --references', 'dev': list(exp.dev),
        'panel': {'sha256': panel, 'fields': sorted(prices), 'rows': len(close), 'columns': [str(c) for c in close],
                  'first': str(close.index.min().date()), 'last': str(close.index.max().date())},
        'code': code, 'runtime': runtime,
        'trials': {'rows_before': 0, 'reference_rows': len(out), 'sha256': refs, 'returns_sha256': returns},
        'identity_sha256': identity_sha256(manifest_parts(panel, code, runtime, refs, returns)),
    }
    manifest_path(name).write_text(json.dumps(manifest, indent=1) + '\n')
    return out


# ---------------------------------------------------------------- statistics

def _aligned(*series: pd.Series) -> list[pd.Series]:
    """On the union of their days; a day before a series' first trade is a zero return."""
    idx = series[0].index
    for s in series[1:]:
        idx = idx.union(s.index)
    return [s.reindex(idx, fill_value=0.0) for s in series]


def paired(a: pd.Series, b: pd.Series) -> dict:
    """The daily difference a - b: annualized mean and HAC t."""
    x, y = _aligned(a, b)
    d = x - y
    return {'mean_ann': round(float(d.mean() * 252), 6), 't_hac': round(metrics.newey_west_t(d), 4), 'days': len(d)}


def cpcv_splits(n_rows: int, n_folds: int = 10, n_test_folds: int = 2, purged_size: int = 5,
                embargo_size: int = 21):
    """Combinatorial purged CV (de Prado 2018, ch. 12; as skfolio's CombinatorialPurgedCV), in numpy: folds of
    n_rows // n_folds rows (the last takes the remainder); each split tests ``n_test_folds`` folds and trains on the
    rest minus ``purged_size`` rows before and ``purged_size + embargo_size`` rows after each contiguous test block.
    Returns (splits, path_ids, n_paths) in ``lab.research.studies.cpcv_gate.make_splits``' shapes."""
    size = n_rows // n_folds
    if purged_size + embargo_size >= size - 1:
        raise ValueError('folds too short for the purge and embargo')
    fold = np.minimum(np.arange(n_rows) // size, n_folds - 1)
    combos = list(itertools.combinations(range(n_folds), n_test_folds))
    seen = np.zeros(n_folds, dtype=int)
    path_ids = np.zeros((len(combos), n_test_folds), dtype=int)
    splits = []
    for s, test_folds in enumerate(combos):
        tests = [np.flatnonzero(fold == f) for f in test_folds]
        test = np.isin(fold, test_folds)
        train = ~test
        edges = np.flatnonzero(np.diff(np.r_[0, test.astype(int), 0]))
        for start, end in zip(edges[::2], edges[1::2]):  # contiguous test blocks [start, end)
            train[max(0, start - purged_size):start] = False
            train[end:end + purged_size + embargo_size] = False
        for j, f in enumerate(test_folds):
            path_ids[s, j] = seen[f]
            seen[f] += 1
        splits.append((np.flatnonzero(train), tests))
    return splits, path_ids, math.comb(n_folds - 1, n_test_folds - 1)


def pbo(grid: dict[str, pd.Series]) -> dict:
    """CPCV PBO of selecting the best training Sharpe among the grid (``cpcv_gate.cpcv_scores``)."""
    names = list(grid)
    frame = pd.concat(_aligned(*grid.values()), axis=1, keys=names)
    splits, path_ids, n_paths = cpcv_splits(len(frame), **CPCV)
    scores = cpcv_gate.cpcv_scores(frame.set_axis(range(len(names)), axis=1), splits, path_ids, n_paths)
    picks = scores.pop('selected_counts')
    return {**{k: (round(v, 4) if isinstance(v, float) else v) for k, v in scores.items()},
            'selected_counts': {names[int(k)]: v for k, v in picks.items()}, **CPCV}


def _yule_q(a: np.ndarray, b: np.ndarray) -> float | None:
    n11, n10, n01, n00 = (a & b).sum(), (a & ~b).sum(), (~a & b).sum(), (~a & ~b).sum()
    den = n11 * n00 + n10 * n01
    return round(float((n11 * n00 - n10 * n01) / den), 4) if den else None


def diversity(vs: dict[str, pd.DataFrame], live: pd.DataFrame) -> dict:
    """Per vote: the share of asset-days at +1, 0 and -1. Per pair: co-activity (both non-zero), agreement (same sign
    when both are non-zero) and Yule's Q of the bullish indicators. Asset-days with a price on the dev window only."""
    mask = live.to_numpy()
    flat = {k: v.to_numpy()[mask] for k, v in vs.items()}
    shares = {k: {'long': round(float((x > 0).mean()), 4), 'abstain_or_neutral': round(float((x == 0).mean()), 4),
                  'short': round(float((x < 0).mean()), 4)} for k, x in flat.items()}
    pairs = {}
    for i, j in itertools.combinations(flat, 2):
        x, y = flat[i], flat[j]
        both = (x != 0) & (y != 0)
        pairs[f'{i}-{j}'] = {'co_active': round(float(both.mean()), 4),
                             'agreement': round(float((np.sign(x[both]) == np.sign(y[both])).mean()), 4) if both.any() else None,
                             'yule_q_bullish': _yule_q(x > 0, y > 0)}
    return {'asset_days': int(mask.sum()), 'shares': shares, 'pairs': pairs}


def _spearman(x: pd.Series, y: pd.Series) -> float | None:
    if len(x) < 3 or x.nunique() < 2 or y.nunique() < 2:
        return None
    return round(float(x.rank().corr(y.rank())), 4)


def hit_and_ic(signals: dict[str, pd.DataFrame], open_: pd.DataFrame, rows: np.ndarray) -> dict:
    """For each signal, on the sampled decision rows: the next ``HORIZON``-row open-to-open return (entered at the next
    open, as traded), the hit rate when long (return > 0) and when short (return < 0) against the base rate, and the
    pooled Spearman IC. Returns that would end after the dev end are NaN and dropped."""
    fwd = open_.shift(-(HORIZON + 1)) / open_.shift(-1) - 1
    f = fwd.iloc[rows].stack().dropna()
    out = {'horizon_rows': HORIZON, 'base_up': round(float((f > 0).mean()), 4), 'samples': int(len(f))}
    for name, frame in signals.items():
        s = frame.iloc[rows].stack().reindex(f.index)
        longs, shorts = f[s > 0], f[s < 0]
        out[name] = {'n_long': int(len(longs)), 'hit_long': round(float((longs > 0).mean()), 4) if len(longs) else None,
                     'n_short': int(len(shorts)),
                     'hit_short': round(float((shorts < 0).mean()), 4) if len(shorts) else None,
                     'ic': _spearman(s, f)}
    return out


def _stats(summary: dict) -> dict:
    return {k: summary[k] for k in STAT_KEYS if k in summary}


# ---------------------------------------------------------------- the dev report

def report(name: str, prices: dict | None = None, save: bool = True) -> dict:
    exp = registry.Experiment.load(name)
    state = registry.load_state(name)
    if 'selected' not in state:
        raise SystemExit(f'{name}: run develop first')
    if state.get('holdout'):
        raise SystemExit(f'{name}: the holdout was already looked at; the dev report is written before the look')
    unfinished = unfinished_siblings()
    if unfinished:
        raise SystemExit(f'{name}: refusing the dev report; both consensus experiments\' references and grids complete '
                         f'before either report (pre-registered; the family DSR reads both): {"; ".join(unfinished)}. '
                         'Nothing was written.')
    prices = dev_prices(exp) if prices is None else prices
    check_dev_only(exp, prices)
    manifest = verify_frozen_inputs(name, prices)  # before any computation or write
    ls = name.endswith('-ls')
    grid = {label(c): c for c in exp.configs()}
    refs = {label(c): c for c in reference_configs(name)}
    compare = {'mean vote': {**exp.fixed, **MEAN_VOTE}}
    if ls:
        compare['long side'] = {**exp.fixed, **LONG_SIDE}
    nets, summaries = {}, {}
    for key, config in {**grid, **refs, **{f'cmp:{k}': v for k, v in compare.items()}}.items():
        r, daily = dev_net(exp, prices, config)
        nets[key], summaries[key] = r, metrics.summary(r, daily)
    stats = {k: _stats(s) for k, s in summaries.items()}
    reference_rows = verify_reference_rows(name, manifest, refs, summaries, nets)  # still before any write
    develop_rows = verify_develop_rows(name, exp, state, manifest, grid, summaries, nets)  # still before any write
    chosen = label(state['selected'])
    fam = family.family_dsr(nets[chosen], family.family_of(name))
    identity = report_identity(manifest, develop_rows, nets, fam.pop('ledger'))  # the family rows the DSR read
    saved = saved_identities(name, state)
    if save and any(v != identity['sha256'] for v in saved.values()):
        prior = next((v for v in saved.values() if v), None)
        raise SystemExit(f'{name}: refusing to save the dev report; the dev decision is recorded once (pre-registered) '
                         f'and the saved report {prior[:16] if prior else "(no identity)"} evaluated other inputs than '
                         f'this one {identity["sha256"][:16]}: {"; ".join(_identity_diff(name, identity))}. Nothing '
                         'was written: the saved report, its verdict and its conditions stay, and this evaluation is '
                         'reviewed separately (--dry-run computes it without writing).')
    vs_mean = paired(nets[chosen], nets['cmp:mean vote'])
    cv = pbo({k: nets[k] for k in grid})
    conditions = [
        ('registry dev DSR', state['dev_dsr'], f">= {BARS['dev_dsr']}", state['dev_dsr'] >= BARS['dev_dsr']),
        ('family DSR', fam['dsr'], f">= {BARS['family_dsr']}", fam['dsr'] >= BARS['family_dsr']),
        ('paired HAC t vs the mean vote', vs_mean['t_hac'], f">= {BARS['paired_t']}", vs_mean['t_hac'] >= BARS['paired_t']),
        ('CPCV PBO', cv['pbo'], f"< {BARS['max_pbo']}", cv['pbo'] is not None and cv['pbo'] < BARS['max_pbo']),
    ]
    short_leg = None
    if ls:
        short_leg = paired(nets[chosen], nets['cmp:long side'])
        conditions.append(('short leg paired contribution (mean > 0, HAC t)', short_leg['t_hac'],
                           f">= {BARS['short_leg_t']}, mean > 0",
                           short_leg['mean_ann'] > 0 and short_leg['t_hac'] >= BARS['short_leg_t']))
    close = prices['close'][exp.fixed['assets']]
    vs = sc.votes(prices['close'], exp.fixed['assets'], **{k: exp.fixed[k] for k in VOTE_KEYS if k in exp.fixed})
    dev_rows = (close.index >= pd.Timestamp(exp.dev[0])) & (close.index <= pd.Timestamp(exp.dev[1]))
    live = pd.DataFrame(close.notna().to_numpy() & dev_rows[:, None], index=close.index, columns=close.columns)
    sel = state['selected']
    signals = {**vs, 'mean': sum(vs.values()) / len(vs),
               'consensus': sc.consensus(list(vs.values()), sel['rule'], sel.get('short_rule', sc.SHORT_NONE))}
    sample = np.flatnonzero(dev_rows & (np.arange(len(close)) % int(sel.get('rebalance', 21)) == 0))
    ok = all(c[3] for c in conditions)
    out = {
        'experiment': name, 'generated_at': registry._now(), 'dev': list(exp.dev), 'issue': 613,
        'frozen_inputs': {'manifest': manifest_path(name).name, 'identity_sha256': manifest['identity_sha256'],
                          'panel_sha256': manifest['panel']['sha256'], 'code': manifest['code'],
                          'runtime': manifest['runtime'], 'reference_rows_verified': len(reference_rows),
                          'develop_rows_verified': len(develop_rows)},
        'report_identity': identity,
        'trials': registry.trial_count(name), 'grid': list(grid), 'references': list(refs),
        'selected': chosen, 'selected_config': sel,
        'dev_sharpe_recorded': state['dev_stats']['sharpe'], 'dev_sharpe_recomputed': stats[chosen]['sharpe'],
        'registry_dev_dsr': state['dev_dsr'], 'family': fam, 'paired_vs_mean_vote': vs_mean,
        'short_leg_contribution': short_leg, 'cpcv': cv,
        'diversity': diversity(vs, live), 'hit_rate_ic': hit_and_ic(signals, prices['open'][exp.fixed['assets']], sample),
        'stats': stats,
        'conditions': [{'condition': c, 'value': v, 'bar': b, 'ok': bool(o)} for c, v, b, o in conditions],
        'holdout_eligible': ok,
        'decision': ('dev conditions hold: the one holdout look waits for OD1 (#611) and Astra\'s blind replication' if ok
                     else 'dev FAIL: ' + '; '.join(f'{c} {v} (needs {b})' for c, v, b, o in conditions if not o)
                     + '. No holdout (pre-registered).'),
    }
    late = code_changes(manifest['code'])  # nothing the report ran may have loaded code the manifest did not freeze
    if late:
        _refuse(name, manifest_path(name), manifest.get('written_at'), [f'during the report: {c}' for c in late])
    if save:
        if not ok:
            state['verdict'] = 'FAIL'
            state['reasons'] = [f'{c} {v} (needs {b})' for c, v, b, o in conditions if not o] + [
                'dev conditions (pre-registered, #613): stopped at development, holdout not run']
        state['dev_conditions'] = out['conditions']
        state['dev_report_identity'] = identity['sha256']
        registry._save_state(name, state)
        report_path(name).write_text(json.dumps(out, indent=1, default=str) + '\n')
        report_path(name, 'md').write_text(markdown(out))
    return out


def _f(x, digits=2, pct=False):
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return '—'
    return f'{x:.1%}' if pct else f'{x:.{digits}f}'


def markdown(res: dict) -> str:
    fam, cv = res['family'], res['cpcv']
    lines = [f"## {res['experiment']}: dev report ({res['dev'][0]}..{res['dev'][1]}, stressed costs)", '',
             f"**{res['decision']}**", '',
             f"Selected `{res['selected']}`; dev Sharpe {_f(res['dev_sharpe_recorded'])} (recomputed "
             f"{_f(res['dev_sharpe_recomputed'])}); {res['trials']} trials (grid {len(res['grid'])} + references "
             f"{len(res['references'])}).", '',
             f"Frozen inputs: `{res['frozen_inputs']['manifest']}` identity "
             f"`{res['frozen_inputs']['identity_sha256'][:16]}` ({len(res['frozen_inputs']['code'])} code and "
             f"spec files, {res['frozen_inputs']['runtime']['python']}, numpy "
             f"{res['frozen_inputs']['runtime']['modules']['numpy']}, pandas "
             f"{res['frozen_inputs']['runtime']['modules']['pandas']}); "
             f"{res['frozen_inputs']['reference_rows_verified']} reference and "
             f"{res['frozen_inputs']['develop_rows_verified']} develop rows equal their recomputation.", '',
             f"Report identity `{res['report_identity']['sha256'][:16]}`: family ledger of "
             f"{res['report_identity']['family_ledger']['n']} trials "
             f"({res['report_identity']['family_ledger']['distinct_rows']} distinct rows, "
             f"`{res['report_identity']['family_ledger']['sha256'][:16]}`), "
             f"{len(res['report_identity']['returns_sha256'])} evaluated return series.", '',
             '| condition | value | bar | ok |', '|---|---:|---|---|']
    lines += [f"| {c['condition']} | {_f(c['value'], 3)} | {c['bar']} | {'yes' if c['ok'] else '**no**'} |"
              for c in res['conditions']]
    lines += ['', f"Family DSR: {fam['trials']} distinct trials over {len(fam['experiments'])} experiments, expected "
              f"max Sharpe {_f(fam['expected_max_sharpe_ann'])} annualized. Paired vs the mean vote: "
              f"{_f(res['paired_vs_mean_vote']['mean_ann'], pct=True)}/yr. CPCV: {cv['splits']} splits, "
              f"{cv['paths_positive']}/{cv['paths']} paths with Sharpe > 0, picks {cv['selected_counts']}."]
    if res['short_leg_contribution']:
        s = res['short_leg_contribution']
        lines.append(f"Short leg paired contribution: {_f(s['mean_ann'], pct=True)}/yr, HAC t {_f(s['t_hac'])}.")
    lines += ['', '| series | Sharpe | CAGR | max DD | exposure | turnover/yr | cost/yr | short |',
              '|---|---:|---:|---:|---:|---:|---:|---:|']
    for k, s in res['stats'].items():
        lines.append(f"| {k} | {_f(s['sharpe'])} | {_f(s['cagr'], pct=True)} | {_f(s['max_dd'], pct=True)} | "
                     f"{_f(s.get('avg_exposure'))} | {_f(s.get('turnover_per_year'), 1)} | "
                     f"{_f(s.get('cost_drag_per_year'), pct=True)} | {_f(s.get('avg_short'))} |")
    d, h = res['diversity'], res['hit_rate_ic']
    lines += ['', f"Vote diversity over {d['asset_days']} asset-days (agreement when both vote; Yule's Q of bullish "
              'calls):', '', '| pair | co-active | agreement | Yule Q |', '|---|---:|---:|---:|']
    lines += [f"| {k} | {_f(p['co_active'])} | {_f(p['agreement'])} | {_f(p['yule_q_bullish'])} |"
              for k, p in d['pairs'].items()]
    lines += ['', f"Hit rate and IC on {h['samples']} sampled asset-rebalances, next {h['horizon_rows']} rows open to "
              f"open (base rate up {_f(h['base_up'])}):", '',
              '| signal | n long | hit long | n short | hit short | IC |', '|---|---:|---:|---:|---:|---:|']
    for k, v in h.items():
        if isinstance(v, dict):
            lines.append(f"| {k} | {v['n_long']} | {_f(v['hit_long'])} | {v['n_short']} | {_f(v['hit_short'])} | "
                         f"{_f(v['ic'], 3)} |")
    return '\n'.join(lines) + '\n'


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.consensus')
    act = ap.add_mutually_exclusive_group(required=True)
    act.add_argument('--references', metavar='EXPERIMENT', help='append the counted references (before develop)')
    act.add_argument('--report', metavar='EXPERIMENT', help='write the dev report and check the dev conditions')
    ap.add_argument('--dry-run', action='store_true', help='with --report: compute and print it, write nothing')
    args = ap.parse_args(argv)
    if args.dry_run and not args.report:
        ap.error('--dry-run goes with --report')
    if args.references:
        for row in append_references(args.references):
            print(f"{args.references:24} {label(row['config']):16} sharpe={row['sharpe']:.2f} "
                  f"sr_per_period={row['sr_per_period']:.4f}")
    else:
        res = report(args.report, save=not args.dry_run)
        print(markdown(res))


if __name__ == '__main__':
    main()

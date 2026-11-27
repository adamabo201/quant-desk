"""Discovery null calibration (D1, #615): how often the survivor rule passes a zero-edge candidate, and how often it
recovers a planted one, before any real discovery campaign runs.

    python -m lab.research.studies.discovery_null            # the pre-registered run (skfolio; on the PC via ops/pc/research_local.sh)
    python -m lab.research.studies.discovery_null --timing   # 2 campaigns per phase on random data: the runtime estimate,
                                                    # reads no data, writes nothing

Experiment ``lab/experiments/discovery-null-calibration.toml`` (pre-registered, amendments 1 and 2; its [fixed] table is
the spec):

* **Data.** The 11-ETF panel is cut at the dev end (2017-12-31) before anything is computed; no later row is read.
  Its overnight and intraday returns, each demeaned, are the source rows.
* **The zero-edge null (signed-rows-v1).** A stationary block bootstrap (mean block 5) of whole source rows on the
  real calendar (400 warm-up rows, then the dev window), each row's overnight and intraday vectors multiplied by
  independent Rademacher signs. Every execution-period return then has zero conditional mean given all earlier
  prices, and the overnight x intraday product has zero mean, so no candidate or execution timing has an expected
  gross edge (``synthetic_panel``).
* **Cohorts** (disjoint seed namespaces). *Calibration* (50 campaigns, spawn_key (0, k)) only estimates and freezes the
  variance floors and the planted candidates' kappas. *Assessment* (100 campaigns, spawn_key (1, c)) evaluates the
  frozen values: null N = 200, null N = 50 (its first 50 candidates) and planted N = 200 (the plant on one candidate),
  paired; their rates and intervals are conditional on the frozen floors and kappas (amendment 2). *Dependence
  stress* (50 campaigns) is assessment campaign c's row path and draw without the signs, the original demeaned
  bootstrap: a diagnostic, never the FPR certificate and never in the decision.
* **Candidates.** Target weights from ``lab.research.discovery.compose`` (STRATEGIES outputs and the lab.strategies.library sizing
  helpers; nothing registered), net returns from ``lab.research.backtest.run`` (next_open, 8 bp/side, 1%/yr borrow).
* **Survivor rule.** DSR >= 0.90 with N = every candidate and the frozen floor; campaign-level CPCV through
  ``cpcv_gate.make_splits`` / ``cpcv_scores`` / ``agrees`` (unmodified); both dev halves positive; positive at 2x
  cost.
* **The plant.** + kappa x exposure on one candidate picked before any assessment panel exists, kappa frozen from the
  calibration cohort so the stressed net Sharpe is 1.0 under the pooled moments, with
  Var(net + k g) = Var(net) + 2 k Cov(net, g) + k^2 Var(g) (``plant_moments``, ``solve_kappa``). A statistical
  diagnostic of power, not an executable edge. The realized mean minus 1.0, with its standard error, checks the
  kappas' shared calibration error (``plant_report``).
* **Output.** ``results/discovery_null.json`` and ``.md``, and one trial row per configuration (5 rows: 3 assessment,
  2 dependence stress).
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import backtest, metrics, registry
from lab.data import loaders as data
from lab.research.discovery import compose, grammar, stats
from lab.paths import REPO
from lab.research.studies import cpcv_gate

EXPERIMENT = 'discovery-null-calibration'
STUDY = 'discovery_null'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
PPY = 252
POWER_NS = (10, 25, 50, 100, 200, 430, 1000)
POWER_SHARPES = (0.5, 0.75, 1.0, 1.25, 1.5)
MINBTL_SHARPES = (0.5, 1.0, 1.5)
NULL_GENERATOR = 'signed-rows-v1'
CALIBRATION, ASSESSMENT = 0, 1  # the cohorts' spawn-key prefixes (disjoint seed namespaces)
QUANTILES = (5, 25, 50, 75, 95)


# ---------------------------------------------------------------- the spec

def spec() -> dict:
    """The pre-registered configuration, checked against the code it names (grammar, cpcv_gate constants)."""
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    cfg = {
        'universe': list(exp.universe), 'dev': list(exp.dev), 'seed': int(f['seed']),
        'campaigns': int(f['campaigns']), 'n_candidates': [int(n) for n in f['n_candidates']],
        'planted_campaigns': int(f['planted_campaigns']), 'planted_n': int(f['planted_n']),
        'planted_sharpe': float(f['planted_sharpe']), 'calibration_campaigns': int(f['calibration_campaigns']),
        'stress_campaigns': int(f['stress_campaigns']), 'null_generator': f['null_generator'],
        'mean_block': float(f['mean_block']),
        'warmup_rows': int(f['warmup_rows']), 'cost_bps': float(exp.stress_cost_bps),
        'check_cost_multiple': float(f['check_cost_multiple']), 'borrow': float(exp.borrow['default']),
        'dsr_min': float(f['dsr_min']), 'n_folds': int(f['n_folds']), 'n_test_folds': int(f['n_test_folds']),
        'purged_size': int(f['purged_size']), 'embargo_size': int(f['embargo_size']),
        'max_pbo': float(f['max_pbo']), 'min_positive_paths': int(f['min_positive_paths']),
        'spa_reps': int(f['spa_reps']), 'spa_mean_block': float(f['spa_mean_block']),
        'grammar': f['grammar'], 'primitives': list(f['primitives']), 'grammar_space': int(f['grammar_space']),
    }
    check_spec(cfg, f, exp)
    return cfg


def check_spec(cfg: dict, f: dict, exp) -> None:
    problems = []
    if f['cost_bps_per_side'] != exp.stress_cost_bps:
        problems.append('cost_bps_per_side differs from stress_cost_bps')
    if f['borrow_per_year'] != exp.borrow.get('default'):
        problems.append('borrow_per_year differs from borrow.default')
    if (cfg['max_pbo'], cfg['min_positive_paths']) != (cpcv_gate.MAX_PBO, cpcv_gate.MIN_POSITIVE_PATHS):
        problems.append('max_pbo / min_positive_paths differ from lab.research.studies.cpcv_gate')
    if cfg['grammar'] != grammar.GRAMMAR_VERSION:
        problems.append(f"grammar {cfg['grammar']} is not the code's {grammar.GRAMMAR_VERSION}")
    if cfg['primitives'] != sorted(grammar.PRIMITIVES):
        problems.append('primitives differ from lab.research.discovery.grammar.PRIMITIVES')
    if cfg['grammar_space'] != len(grammar.space()):
        problems.append(f"grammar_space {cfg['grammar_space']} != {len(grammar.space())}")
    if cfg['null_generator'] != NULL_GENERATOR:
        problems.append(f"null_generator {cfg['null_generator']} is not the code's {NULL_GENERATOR}")
    if exp.kind != 'gate_study' or exp.live is not False or exp.holdout[0] != 'none':
        problems.append('must be a gate_study with live = false and no holdout')
    if problems:
        raise SystemExit(f'{EXPERIMENT}: the spec and the code disagree: ' + '; '.join(problems))


def check_design(cfg: dict) -> None:
    """The nested design: planted campaigns are the assessment campaigns at the largest N; a stress campaign reuses
    an assessment campaign's seeds; the floors need at least one calibration campaign."""
    ns = cfg['n_candidates']
    if (ns != sorted(set(ns)) or cfg['planted_n'] != ns[-1] or cfg['planted_campaigns'] != cfg['campaigns']
            or ns[-1] > cfg['grammar_space'] or cfg['calibration_campaigns'] < 1
            or not 0 <= cfg['stress_campaigns'] <= cfg['campaigns']):
        raise ValueError(f'unsupported design: n_candidates {ns}, planted_n {cfg["planted_n"]}, '
                         f'planted_campaigns {cfg["planted_campaigns"]}, campaigns {cfg["campaigns"]}, '
                         f'calibration_campaigns {cfg["calibration_campaigns"]}, '
                         f'stress_campaigns {cfg["stress_campaigns"]}')


def configs(cfg: dict) -> list[tuple[str, int]]:
    """The assessment configurations (they decide the hypothesis)."""
    return [('null', n) for n in cfg['n_candidates']] + [('planted', cfg['planted_n'])]


def label(mode: str, n: int) -> str:
    return f'{mode}-{n}'


# ---------------------------------------------------------------- data: cut at the dev end, then demeaned legs

def cut(prices: dict, dev_end: str) -> dict:
    """Every field cut at the dev end: the first thing done to any panel (no later row is ever read)."""
    return {k: v.loc[:dev_end].copy() for k, v in prices.items()}


def load_source(cfg: dict, loader=None) -> dict:
    return cut((loader or data.panel)(list(cfg['universe'])), cfg['dev'][1])


def source_returns(prices: dict, universe: list[str]) -> dict:
    """Demeaned overnight and intraday returns of the rows where every symbol has an open, a close and a previous
    close, plus the calendar and a fingerprint of what was used."""
    close, open_ = prices['close'][universe], prices['open'][universe]
    prev = close.shift(1)
    on, intra = open_ / prev - 1, close / open_ - 1
    ok = (np.isfinite(on.to_numpy()) & np.isfinite(intra.to_numpy())).all(axis=1)
    on, intra = on.loc[ok], intra.loc[ok]
    if len(on) < 250:
        raise SystemExit(f'only {len(on)} complete source rows for {universe}')
    o, i = on.to_numpy() - on.to_numpy().mean(axis=0), intra.to_numpy() - intra.to_numpy().mean(axis=0)
    if (np.abs(o) >= 1).any() or (np.abs(i) >= 1).any():  # a signed return must keep every price positive
        raise SystemExit('a demeaned return of 100% or more in absolute value; the source panel is broken')
    h = hashlib.sha256()
    for part in (np.ascontiguousarray(o), np.ascontiguousarray(i), on.index.asi8):
        h.update(part.tobytes())
    return {'overnight': o, 'intraday': i, 'rows': on.index, 'calendar': close.index, 'sha256': h.hexdigest()}


def synthetic_index(calendar: pd.DatetimeIndex, dev: list[str], warmup_rows: int) -> pd.DatetimeIndex:
    """The last warmup_rows + dev_rows trading days up to the dev end (warm-up rows end the day before dev start)."""
    cal = calendar[calendar <= pd.Timestamp(dev[1])]
    first = int(cal.searchsorted(pd.Timestamp(dev[0])))
    if first < warmup_rows or first >= len(cal):
        raise SystemExit(f'the calendar has {first} rows before {dev[0]}; {warmup_rows} warm-up rows are needed')
    return cal[first - warmup_rows:]


# ---------------------------------------------------------------- the generators: the null and the dependence stress

def row_path(n_source: int, rows: int, rng: np.random.Generator, mean_block: float) -> np.ndarray:
    """One stationary-bootstrap path (Politis & Romano 1994) of ``rows`` source-row indices."""
    return stats.stationary_bootstrap_indices(n_source, rows, 1, mean_block, rng)[0]


def leg_signs(rows: int, rng: np.random.Generator) -> np.ndarray:
    """Rademacher signs, (rows, 2): column 0 signs the overnight leg, column 1 the intraday leg (1 - 2 x a fair
    integer draw), independent across rows and legs."""
    return 1 - 2 * rng.integers(0, 2, size=(rows, 2))


def prices_from_legs(on: np.ndarray, intra: np.ndarray, index: pd.DatetimeIndex, universe: list[str]) -> dict:
    """OHLC prices from 100: open_t = close_(t-1) (1 + overnight), close_t = open_t (1 + intraday)."""
    close = 100.0 * np.cumprod((1 + on) * (1 + intra), axis=0)
    prev = np.vstack([np.full((1, close.shape[1]), 100.0), close[:-1]])
    open_ = prev * (1 + on)
    frame = lambda a: pd.DataFrame(a, index=index, columns=universe)
    return {'open': frame(open_), 'high': frame(np.maximum(open_, close)), 'low': frame(np.minimum(open_, close)),
            'close': frame(close), 'volume': frame(np.zeros_like(close))}


def synthetic_panel(src: dict, index: pd.DatetimeIndex, universe: list[str], rng: np.random.Generator,
                    mean_block: float, sign_rng: np.random.Generator | None = None, signed: bool = True) -> dict:
    """The zero-edge null (signed-rows-v1): one row path of whole source rows (shared by every symbol), each row's
    demeaned overnight vector times s_on_t and intraday vector times s_id_t, independent Rademacher signs drawn from
    ``sign_rng`` (``rng`` after the path when not given). Each leg's return then has zero conditional mean given every
    earlier price, and the overnight x intraday product has zero mean: no target, size or execution timing has an
    expected gross edge, while the within-leg cross-asset correlation and the rows' magnitudes and short-horizon
    clustering are kept.

    ``signed=False`` is the dependence stress: the same row path, unsigned (the original demeaned bootstrap). It keeps
    the source's within-block serial dependence and same-row overnight/intraday covariance, so it is not a null."""
    path = row_path(len(src['overnight']), len(index), rng, mean_block)
    on, intra = src['overnight'][path], src['intraday'][path]
    if signed:
        s = leg_signs(len(index), sign_rng if sign_rng is not None else rng)
        on, intra = on * s[:, :1], intra * s[:, 1:]
    return prices_from_legs(on, intra, index, universe)


def null_panel(src: dict, index: pd.DatetimeIndex, cfg: dict, seeds: dict) -> dict:
    return synthetic_panel(src, index, cfg['universe'], np.random.default_rng(seeds['path']), cfg['mean_block'],
                           sign_rng=np.random.default_rng(seeds['signs']))


def stress_panel(src: dict, index: pd.DatetimeIndex, cfg: dict, seeds: dict) -> dict:
    return synthetic_panel(src, index, cfg['universe'], np.random.default_rng(seeds['path']), cfg['mean_block'],
                           signed=False)


# ---------------------------------------------------------------- candidates

def candidate_returns(prices: dict, exprs: list[str], dev_index: pd.DatetimeIndex, cost_bps: float,
                      borrow: float, panel: compose.Panel | None = None) -> dict:
    """Each candidate's dev-row series from ``lab.research.backtest.run`` (0 before its first trade): net, the trading cost,
    the drag (cost + borrow), the held gross exposure and gross return; and the degenerate mask. ``panel`` shares one
    panel's primitive votes between calls."""
    panel = panel if panel is not None else compose.Panel(prices)
    shape = (len(dev_index), len(exprs))
    out = {k: np.zeros(shape) for k in ('net', 'cost', 'drag', 'exposure', 'gross')}
    for j, expr in enumerate(exprs):
        target = compose.target_weights(expr, panel)
        d = backtest.run(prices, target, 'next_open', cost_bps, borrow).daily.reindex(dev_index).fillna(0.0)
        out['net'][:, j] = d['net'].to_numpy()
        out['cost'][:, j] = d['cost'].to_numpy()
        out['drag'][:, j] = (d['cost'] + d['borrow']).to_numpy()
        out['exposure'][:, j] = d['exposure'].to_numpy()
        out['gross'][:, j] = d['gross'].to_numpy()
    out['degenerate'] = (out['exposure'] == 0).all(axis=0) | (out['net'].std(axis=0, ddof=1) == 0)
    return out


def duplicates(x: np.ndarray) -> int:
    """Candidates whose dev net series repeats an earlier candidate's exactly."""
    return int(x.shape[1] - len(np.unique(x.T, axis=0)))


# ---------------------------------------------------------------- the plant: moments, kappa, the planted series

MOMENT_SUMS = ('n', 'net', 'net2', 'drag', 'g', 'g2', 'drag_g', 'net_g')


def moment_sums(net: np.ndarray, drag: np.ndarray, exposure: np.ndarray) -> dict:
    """The sums the plant's moments need, so panels pool by adding them."""
    net, drag, g = (np.asarray(a, dtype=float) for a in (net, drag, exposure))
    return {'n': len(net), 'net': float(net.sum()), 'net2': float(net @ net), 'drag': float(drag.sum()),
            'g': float(g.sum()), 'g2': float(g @ g), 'drag_g': float(drag @ g), 'net_g': float(net @ g)}


def add_sums(a: dict | None, b: dict) -> dict:
    return dict(b) if a is None else {k: a[k] + b[k] for k in MOMENT_SUMS}


def plant_moments(sums: dict) -> dict:
    """The planted candidate's moments (ddof 1) under the null's identities: E[gross] = 0 and Cov(gross, g) = 0
    (g and the drag are fixed at the previous close, and each leg's return has zero conditional mean), so
    E[net] = -E[drag] and Cov(net, g) = -Cov(drag, g). The plain sample mean and covariance are kept beside them."""
    n = sums['n']
    if n < 2:
        raise ValueError('the plant needs at least two rows')
    cov = lambda xy, x, y: (sums[xy] - sums[x] * sums[y] / n) / (n - 1)
    mean_drag, cov_drag_g = sums['drag'] / n, cov('drag_g', 'drag', 'g')
    return {'rows': n, 'mean_net': -mean_drag, 'cov_net_g': -cov_drag_g, 'var_net': cov('net2', 'net', 'net'),
            'mean_g': sums['g'] / n, 'var_g': cov('g2', 'g', 'g'), 'mean_drag': mean_drag, 'cov_drag_g': cov_drag_g,
            'mean_net_sample': sums['net'] / n, 'cov_net_g_sample': cov('net_g', 'net', 'g')}


def planted_sharpe(m: dict, kappa: float, mean: str = 'mean_net', cov: str = 'cov_net_g') -> float:
    """Per-period Sharpe of net + kappa g: (E[net] + k E[g]) / sqrt(Var(net) + 2 k Cov(net, g) + k^2 Var(g))."""
    var = m['var_net'] + 2 * kappa * m[cov] + kappa ** 2 * m['var_g']
    return (m[mean] + kappa * m['mean_g']) / math.sqrt(var) if var > 0 else 0.0


def solve_kappa(m: dict, sharpe: float, ppy: int = PPY) -> float | None:
    """The larger root k of (E[net] + k E[g])^2 = s^2 (Var(net) + 2 k Cov(net, g) + k^2 Var(g)), s the per-period
    target, which has E[net] + k E[g] > 0: the planted series' Sharpe is then exactly ``sharpe`` under ``m``. None
    when the candidate cannot carry the edge (no exposure, no variance, or E[g]^2 <= s^2 Var(g))."""
    s2 = (sharpe / math.sqrt(ppy)) ** 2
    a = m['mean_g'] ** 2 - s2 * m['var_g']
    b = 2 * (m['mean_net'] * m['mean_g'] - s2 * m['cov_net_g'])
    c = m['mean_net'] ** 2 - s2 * m['var_net']
    if not (m['mean_g'] > 0 and m['var_net'] > 0 and a > 0):
        return None
    disc = b * b - 4 * a * c
    if disc < 0:
        return None
    q = -0.5 * (b + math.copysign(math.sqrt(disc), b))  # the numerically stable pair of roots: q / a and c / q
    k = max([q / a] + ([c / q] if q != 0 else []))
    if m['mean_net'] + k * m['mean_g'] <= 0:
        return None
    return k


def plant(net: np.ndarray, drag: np.ndarray, exposure: np.ndarray, sharpe: float, ppy: int = PPY):
    """The net series with a return-level edge + kappa x g_t (g_t the held gross exposure), kappa solved on these
    series' own moments under the null's identities, so the planted Sharpe is ``sharpe`` with the exposure's variance
    and covariance counted. The study freezes kappa from the pooled calibration panels instead (``calibrate``).
    Returns (series, kappa)."""
    kappa = solve_kappa(plant_moments(moment_sums(net, drag, exposure)), sharpe, ppy)
    if kappa is None:
        raise ValueError('a candidate with no exposure (or no positive root) cannot carry a planted edge')
    return np.asarray(net, dtype=float) + kappa * np.asarray(exposure, dtype=float), kappa


# ---------------------------------------------------------------- the survivor rule

def score(R: pd.DataFrame, cost: np.ndarray, degenerate: np.ndarray, cv: tuple, cfg: dict, spa_seed,
          diagnostics: bool = True) -> dict:
    """Everything that does not depend on the variance floor: the Sharpes, the campaign CPCV, the halves, the 2x
    cost check, and (``diagnostics``) the t-stats, Holm, BH, SPA and hurdles."""
    x = R.to_numpy()
    rows, n = x.shape
    srs = stats.per_period_sharpes(x)
    srs[degenerate] = 0.0
    cp = cpcv_gate.cpcv_scores(R, *cv)
    cpcv_ok, why = cpcv_gate.agrees(cp, cv[2])
    half = rows // 2
    halves = (x[:half].mean(axis=0) > 0) & (x[half:].mean(axis=0) > 0)
    check = (x - (cfg['check_cost_multiple'] - 1) * cost).mean(axis=0) > 0
    live = np.flatnonzero(~degenerate)
    best = int(live[np.argmax(srs[live])]) if len(live) else None
    out = {
        'n': n, 'srs': srs, 'own_var': float(np.var(srs, ddof=1)), 'degenerate': degenerate,
        'cpcv': {'pbo': cp['pbo'], 'paths_positive': cp['paths_positive'],
                 'path_sharpe_median': round(cp['path_sharpe_median'], 4), 'ok': bool(cpcv_ok)},
        'halves': halves, 'check': check, 'best': best, 'duplicates': duplicates(x), 'diagnostics': diagnostics,
        't': None,
    }
    if diagnostics:
        t = np.array([0.0 if degenerate[j] else metrics.newey_west_t(R.iloc[:, j]) for j in range(n)])
        p = stats.one_sided_p(t)
        hurdles = stats.hlz_hurdles(n)
        s = stats.spa(x, cfg['spa_reps'], cfg['spa_mean_block'], np.random.default_rng(spa_seed))
        out.update({'t': t, 'holm': int(stats.holm(p)[0].sum()), 'bh': int(stats.benjamini_hochberg(p)[0].sum()),
                    'spa_p': s['p_consistent'],
                    'best_t_hlz': bool(best is not None and t[best] >= hurdles['hlz']),
                    'best_t_bonferroni': bool(best is not None and t[best] >= hurdles['bonferroni'])})
    return out


def apply_rule(R: pd.DataFrame, scored: dict, var_floor: float, cfg: dict) -> dict:
    """DSR per candidate against N = every candidate and max(own variance, floor); then the four legs."""
    n, deg = scored['n'], scored['degenerate']
    emax = stats.expected_max_sr(scored['srs'], n_trials=n, var_floor=var_floor)
    dsr = np.array([0.0 if deg[j] else metrics.psr(R.iloc[:, j], emax) for j in range(n)])
    dsr_ok = dsr >= cfg['dsr_min']
    survive = ~deg & dsr_ok & scored['cpcv']['ok'] & scored['halves'] & scored['check']
    return {'emax': emax, 'var_used': max(scored['own_var'], var_floor), 'dsr': dsr, 'dsr_ok': dsr_ok,
            'survive': survive}


# ---------------------------------------------------------------- seeds and the assessment plan

def campaign_seeds(seed: int, cohort: int, c: int) -> dict:
    """Campaign c of a cohort (CALIBRATION or ASSESSMENT): SeedSequence(seed, spawn_key = (cohort, c)).spawn(5) is,
    in order, the row path, the null's signs, the candidate draw (its first uint64 state word is the grammar draw
    seed), the planted pick and the SPA bootstrap."""
    path, signs, draw, planted, spa = np.random.SeedSequence(entropy=seed, spawn_key=(cohort, c)).spawn(5)
    return {'spawn_key': (cohort, c), 'path': path, 'signs': signs,
            'draw': int(draw.generate_state(1, dtype=np.uint64)[0]), 'planted': planted, 'spa': spa}


def assessment_plan(cfg: dict) -> list[dict]:
    """Every assessment campaign's seeds, candidates and planted-pick order, fixed before any panel exists."""
    big = cfg['planted_n']
    plan = []
    for c in range(cfg['campaigns']):
        seeds = campaign_seeds(cfg['seed'], ASSESSMENT, c)
        plan.append({'campaign': c, 'seeds': seeds, 'exprs': grammar.draw(big, seeds['draw']),
                     'order': np.random.default_rng(seeds['planted']).permutation(big)})
    return plan


def default_splits(cfg: dict):
    return lambda rows: cpcv_gate.make_splits(rows, cfg['n_folds'], cfg['n_test_folds'], cfg['purged_size'],
                                              cfg['embargo_size'])


# ---------------------------------------------------------------- phase 1: the calibration cohort (freeze)

def _gross_sharpe_mean(ret: dict) -> float:
    live = ~ret['degenerate']
    return float((stats.per_period_sharpes(ret['gross'])[live] * math.sqrt(PPY)).mean()) if live.any() else 0.0


def _accumulate(sums: dict, prices: dict, panel: compose.Panel, exprs: list[str], dev_index, cfg: dict) -> None:
    ret = candidate_returns(prices, exprs, dev_index, cfg['cost_bps'], cfg['borrow'], panel)
    for j, e in enumerate(exprs):
        sums[e] = add_sums(sums.get(e), moment_sums(ret['net'][:, j], ret['drag'][:, j], ret['exposure'][:, j]))


def calibrate(cfg: dict, src: dict, index: pd.DatetimeIndex, dev_index: pd.DatetimeIndex, plan: list[dict],
              timing: dict, log=print) -> tuple[dict, dict]:
    """The calibration cohort: each campaign's own Sharpe variance per N (the floors are their medians) and, on the
    same panels, the planted candidates' pooled moments (each kappa). Applies no rule. Returns (frozen, report);
    ``frozen`` is everything the assessment and stress campaigns read, with the cohort's identity and a sha256."""
    ns, big = cfg['n_candidates'], cfg['planted_n']
    k_cal = cfg['calibration_campaigns']
    records, sums = [], {}
    choice = [0] * len(plan)
    current = lambda c: plan[c]['exprs'][int(plan[c]['order'][choice[c]])]
    pending = sorted({current(c) for c in range(len(plan))})
    for k in range(k_cal):
        seeds = campaign_seeds(cfg['seed'], CALIBRATION, k)
        t0 = time.perf_counter()
        prices = null_panel(src, index, cfg, seeds)
        panel = compose.Panel(prices)
        ret = candidate_returns(prices, grammar.draw(big, seeds['draw']), dev_index, cfg['cost_bps'], cfg['borrow'],
                                panel)
        srs = stats.per_period_sharpes(ret['net'])
        srs[ret['degenerate']] = 0.0
        records.append({'campaign': k, 'spawn_key': list(seeds['spawn_key']), 'draw_seed': seeds['draw'],
                        'own_var': {str(n): float(np.var(srs[:n], ddof=1)) for n in ns},
                        'degenerate': {str(n): int(ret['degenerate'][:n].sum()) for n in ns},
                        'gross_sharpe_mean': round(_gross_sharpe_mean(ret), 4)})
        t1 = time.perf_counter()
        _accumulate(sums, prices, panel, pending, dev_index, cfg)
        timing['calibration_floor'] += t1 - t0
        timing['calibration_plant'] += time.perf_counter() - t1
        timing['plant_backtests'] += len(pending)
        log(f'calibration {k + 1}/{k_cal}: {big} candidates and {len(pending)} planted candidates')
    floors = {n: float(np.median([r['own_var'][str(n)] for r in records])) for n in ns}

    kappas = {}
    while True:  # the first eligible candidate in each campaign's planted order; ineligible ones are recorded
        retry = []
        for c in range(len(plan)):
            if c in kappas:
                continue
            kappa = solve_kappa(plant_moments(sums[current(c)]), cfg['planted_sharpe'])
            if kappa is not None:
                kappas[c] = kappa
                continue
            choice[c] += 1
            if choice[c] >= big:
                raise SystemExit(f'assessment campaign {c}: no candidate can carry the planted edge')
            retry.append(c)
        pending = sorted({current(c) for c in retry} - set(sums))
        if not retry:
            break
        for k in range(k_cal if pending else 0):  # a further pass over the same calibration panels, new choices only
            t1 = time.perf_counter()
            prices = null_panel(src, index, cfg, campaign_seeds(cfg['seed'], CALIBRATION, k))
            _accumulate(sums, prices, compose.Panel(prices), pending, dev_index, cfg)
            timing['calibration_plant'] += time.perf_counter() - t1
            timing['plant_backtests'] += len(pending)

    plants = []
    for c in range(len(plan)):
        e, m = current(c), plant_moments(sums[current(c)])
        ann = math.sqrt(PPY)
        plants.append({'campaign': c, 'position': int(plan[c]['order'][choice[c]]), 'choice': choice[c],
                       'id': grammar.candidate_id(e)[:12], 'expr': e, 'kappa': kappas[c],
                       'calibration': {**m,
                                       'identity_sharpe': round(planted_sharpe(m, kappas[c]) * ann, 6),
                                       'sample_sharpe': round(planted_sharpe(m, kappas[c], 'mean_net_sample',
                                                                             'cov_net_g_sample') * ann, 4)}})
    frozen = {
        'null_generator': NULL_GENERATOR,
        'cohort': {'name': 'calibration', 'seed': cfg['seed'], 'spawn_key_prefix': CALIBRATION, 'campaigns': k_cal,
                   'draw_seeds': [r['draw_seed'] for r in records], 'plant_panels': k_cal},
        'var_floor': {str(n): v for n, v in floors.items()},
        'plant': [{k: p[k] for k in ('campaign', 'position', 'id', 'kappa')} for p in plants],
    }
    frozen['sha256'] = hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()
    report = {'campaigns': k_cal, 'records': records, 'plants': plants,
              'own_var_quantiles': {str(n): _quantiles([r['own_var'][str(n)] for r in records]) for n in ns},
              'gross_sharpe_mean': round(float(np.mean([r['gross_sharpe_mean'] for r in records])), 4)}
    return frozen, report


# ---------------------------------------------------------------- phase 2: assessment; phase 3: dependence stress

def _base(c: int, p: dict, ret: dict) -> dict:
    return {'campaign': c, 'spawn_key': list(p['seeds']['spawn_key']), 'draw_seed': p['seeds']['draw'],
            'exprs': p['exprs'], 'gross_sharpe_mean': _gross_sharpe_mean(ret)}


def assess(cfg: dict, src: dict, index, dev_index, cv: tuple, plan: list[dict], frozen: dict, timing: dict,
           log=print) -> dict:
    """The assessment campaigns with the frozen floors and kappas: null N = 200, null N = 50 (the first 50) and
    planted N = 200 on the same panel and draw. Nothing here feeds back into a frozen value."""
    floors = {int(n): v for n, v in frozen['var_floor'].items()}
    plants = {p['campaign']: p for p in frozen['plant']}
    out = {label(m, n): [] for m, n in configs(cfg)}
    for c in range(cfg['campaigns']):
        p = plan[c]
        t0 = time.perf_counter()
        prices = null_panel(src, index, cfg, p['seeds'])
        ret = candidate_returns(prices, p['exprs'], dev_index, cfg['cost_bps'], cfg['borrow'])
        j, kappa = plants[c]['position'], plants[c]['kappa']
        planted = ret['net'][:, j] + kappa * ret['exposure'][:, j]
        deg_planted = ret['degenerate'].copy()
        deg_planted[j] = bool((ret['exposure'][:, j] == 0).all() or np.std(planted, ddof=1) == 0)
        R = pd.DataFrame(ret['net'], index=dev_index)
        base = {**_base(c, p, ret), 'planted': {'index': j, 'kappa': kappa}}
        for mode, n in configs(cfg):
            Rc, deg = R.iloc[:, :n], ret['degenerate'][:n]
            if mode == 'planted':
                Rc = R.copy()
                Rc.iloc[:, j] = planted
                deg = deg_planted
            sc = score(Rc, ret['cost'][:, :n], deg, cv, cfg, p['seeds']['spa'])
            out[label(mode, n)].append(record(base, sc, apply_rule(Rc, sc, floors[n], cfg), mode, n))
        timing['assessment'] += time.perf_counter() - t0
        log(f'assessment {c + 1}/{cfg["campaigns"]}: {int(ret["degenerate"].sum())} degenerate')
    return out


def dependence_stress(cfg: dict, src: dict, index, dev_index, cv: tuple, plan: list[dict], frozen: dict,
                      timing: dict, log=print) -> dict:
    """The diagnostic: assessment campaign c's row path and draw without the signs (the original demeaned bootstrap,
    not a zero-edge null), scored at each N with the frozen floors; the survivor rule and its legs only."""
    floors = {int(n): v for n, v in frozen['var_floor'].items()}
    out = {label('stress', n): [] for n in cfg['n_candidates']} if cfg['stress_campaigns'] else {}
    for c in range(cfg['stress_campaigns']):
        p = plan[c]
        t0 = time.perf_counter()
        prices = stress_panel(src, index, cfg, p['seeds'])
        ret = candidate_returns(prices, p['exprs'], dev_index, cfg['cost_bps'], cfg['borrow'])
        R = pd.DataFrame(ret['net'], index=dev_index)
        base = _base(c, p, ret)
        for n in cfg['n_candidates']:
            Rc = R.iloc[:, :n]
            sc = score(Rc, ret['cost'][:, :n], ret['degenerate'][:n], cv, cfg, None, diagnostics=False)
            out[label('stress', n)].append(record(base, sc, apply_rule(Rc, sc, floors[n], cfg), 'stress', n))
        timing['stress'] += time.perf_counter() - t0
        log(f'dependence stress {c + 1}/{cfg["stress_campaigns"]}')
    return out


# ---------------------------------------------------------------- the run

def run(cfg: dict, source: dict, results_dir: Path, trials_path: Path, splits_fn=None, log=print,
        write: bool = True) -> dict:
    """Calibrate and freeze the floors and kappas, assess them on fresh null and planted campaigns, run the
    dependence stress, then write the results and the trial rows."""
    check_design(cfg)
    started = time.perf_counter()
    provenance = registry.provenance_start()
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    universe, dev = cfg['universe'], cfg['dev']
    src = source_returns(cut(source, dev[1]), universe)
    index = synthetic_index(src['calendar'], dev, cfg['warmup_rows'])
    dev_index = index[index >= pd.Timestamp(dev[0])]
    cv = (splits_fn or default_splits(cfg))(len(dev_index))
    timing = {'calibration_floor': 0.0, 'calibration_plant': 0.0, 'plant_backtests': 0, 'assessment': 0.0,
              'stress': 0.0}
    plan = assessment_plan(cfg)
    frozen, calibration = calibrate(cfg, src, index, dev_index, plan, timing, log)
    assessed = assess(cfg, src, index, dev_index, cv, plan, frozen, timing, log)
    stressed = dependence_stress(cfg, src, index, dev_index, cv, plan, frozen, timing, log)
    floors = {int(n): v for n, v in frozen['var_floor'].items()}
    results = {}
    for key, records in list(assessed.items()) + list(stressed.items()):
        mode, n = key.rsplit('-', 1)
        results[key] = summarize(records, mode, int(n), floors[int(n)])
        results[key]['records'] = records
    timing['total'] = time.perf_counter() - started
    res = assemble(cfg, src, index, dev_index, frozen, calibration, results, timing, at)
    if write:
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / f'{STUDY}.json').write_text(json.dumps(res, indent=1, default=str) + '\n')
        write_markdown(res, results_dir / f'{STUDY}.md')
        append_trials(res, trials_path, registry.input_fingerprint({'source': src}), provenance)
    return res


def record(base: dict, sc: dict, rule: dict, mode: str, n: int) -> dict:
    exprs = base['exprs'][:n]
    srs_ann = sc['srs'] * math.sqrt(PPY)
    best = sc['best']
    out = {
        'campaign': base['campaign'], 'spawn_key': base['spawn_key'], 'draw_seed': base['draw_seed'],
        'degenerate': int(sc['degenerate'].sum()), 'duplicates': sc['duplicates'], 'own_var': sc['own_var'],
        'var_used': rule['var_used'], 'expected_max_sharpe': round(rule['emax'] * math.sqrt(PPY), 4),
        'dsr_pass': int(rule['dsr_ok'].sum()),
        'dsr_halves_check': int((rule['dsr_ok'] & sc['halves'] & sc['check']).sum()), 'cpcv': sc['cpcv'],
        'best': None if best is None else {'id': grammar.candidate_id(exprs[best])[:12], 'expr': exprs[best],
                                           'sharpe': round(float(srs_ann[best]), 4),
                                           'dsr': round(float(rule['dsr'][best]), 4),
                                           't': None if sc['t'] is None else round(float(sc['t'][best]), 3)},
        'survivors': [{'id': grammar.candidate_id(exprs[j])[:12], 'expr': exprs[j],
                       'sharpe': round(float(srs_ann[j]), 4), 'dsr': round(float(rule['dsr'][j]), 4)}
                      for j in np.flatnonzero(rule['survive'])],
        'gross_sharpe_mean': round(base['gross_sharpe_mean'], 4),
    }
    if sc['diagnostics']:
        out.update({'spa_p': round(sc['spa_p'], 4), 'holm': sc['holm'], 'bh': sc['bh'],
                    'best_t_hlz': sc['best_t_hlz'], 'best_t_bonferroni': sc['best_t_bonferroni']})
    if mode == 'planted':
        j = base['planted']['index']
        out['planted'] = {'id': grammar.candidate_id(exprs[j])[:12], 'expr': exprs[j],
                          'kappa': base['planted']['kappa'], 'sharpe': round(float(srs_ann[j]), 4),
                          'degenerate': bool(sc['degenerate'][j]),
                          'dsr': round(float(rule['dsr'][j]), 4), 'dsr_ok': bool(rule['dsr_ok'][j]),
                          'halves': bool(sc['halves'][j]), 'check': bool(sc['check'][j]),
                          'is_best': best == j, 'recovered': bool(rule['survive'][j])}
    return out


def _quantiles(values) -> dict:
    return {f'q{q}': float(np.quantile(values, q / 100)) for q in QUANTILES}


METRIC = {'null': 'fpr', 'planted': 'recall', 'stress': 'survivor_rate_under_dependence_stress'}


def summarize(records: list[dict], mode: str, n: int, var_floor: float) -> dict:
    k = len(records)
    hit = (lambda r: r['planted']['recovered']) if mode == 'planted' else (lambda r: bool(r['survivors']))
    hits = sum(hit(r) for r in records)
    lo, hi = stats.clopper_pearson(hits, k)
    rate = lambda f: round(sum(bool(f(r)) for r in records) / k, 4)
    out = {
        'config': label(mode, n), 'mode': mode, 'n_candidates': n, 'campaigns': k,
        'cohort': 'dependence_stress' if mode == 'stress' else 'assessment',
        'role': 'diagnostic' if mode == 'stress' else 'decision',
        'metric': METRIC[mode], 'hits': hits, 'rate': round(hits / k, 4),
        'ci95': [round(lo, 4), round(hi, 4)], 'var_floor': var_floor,
        'own_var_quantiles': _quantiles([r['own_var'] for r in records]),
        'floor_binding': rate(lambda r: r['var_used'] > r['own_var']),
        'legs': {'dsr_any': rate(lambda r: r['dsr_pass']), 'cpcv_ok': rate(lambda r: r['cpcv']['ok']),
                 'dsr_any_and_cpcv': rate(lambda r: r['dsr_pass'] and r['cpcv']['ok']),
                 'dsr_halves_check_any': rate(lambda r: r['dsr_halves_check']),
                 'with_survivor': rate(lambda r: r['survivors'])},
        'survivors_per_campaign': {'mean': round(float(np.mean([len(r['survivors']) for r in records])), 4),
                                   'max': max(len(r['survivors']) for r in records)},
        'diagnostics': {'gross_sharpe_mean': round(float(np.mean([r['gross_sharpe_mean'] for r in records])), 4),
                        'degenerate_mean': round(float(np.mean([r['degenerate'] for r in records])), 3),
                        'duplicates_mean': round(float(np.mean([r['duplicates'] for r in records])), 3)},
    }
    if mode != 'stress':
        out['diagnostics'].update({'spa_p_below_5pct': rate(lambda r: r['spa_p'] < 0.05),
                                   'holm_any': rate(lambda r: r['holm']), 'bh_any': rate(lambda r: r['bh']),
                                   'best_t_above_hlz_3': rate(lambda r: r['best_t_hlz']),
                                   'best_t_above_bonferroni': rate(lambda r: r['best_t_bonferroni'])})
    if mode == 'planted':
        p = [r['planted'] for r in records]
        sharpes = [x['sharpe'] for x in p]
        out['planted'] = {'sharpe_mean': round(float(np.mean(sharpes)), 4),
                          'sharpe_median': round(float(np.median(sharpes)), 4),
                          'sharpe_quantiles': {q: round(v, 4) for q, v in _quantiles(sharpes).items()},
                          'kappa_quantiles': _quantiles([x['kappa'] for x in p]),
                          'degenerate': sum(x['degenerate'] for x in p),
                          'dsr_ok': rate(lambda r: r['planted']['dsr_ok']),
                          'halves': rate(lambda r: r['planted']['halves']),
                          'check': rate(lambda r: r['planted']['check']),
                          'is_best': rate(lambda r: r['planted']['is_best'])}
    return out


def decide(cfg: dict, results: dict) -> tuple[bool, str, str]:
    """The pre-registered decision, on the assessment configurations only (never the dependence stress)."""
    nulls = [results[label('null', n)] for n in cfg['n_candidates']]
    planted = results[label('planted', cfg['planted_n'])]
    fpr_ok = all(r['hits'] <= 0.05 * r['campaigns'] for r in nulls)
    recall_ok = planted['hits'] >= 0.50 * planted['campaigns']
    met = fpr_ok and recall_ok
    parts = [f"FPR {r['rate']:.0%} at N = {r['n_candidates']} (CI {r['ci95'][0]:.0%}-{r['ci95'][1]:.0%})"
             for r in nulls]
    reason = (f"Hypothesis {'met' if met else 'not met'}: " + '; '.join(parts) +
              f"; recall {planted['rate']:.0%} at N = {planted['n_candidates']} "
              f"(CI {planted['ci95'][0]:.0%}-{planted['ci95'][1]:.0%}).")
    decision = (f"discovery-etf-c1 gets the candidate budget N = {cfg['planted_n']} and the frozen calibration "
                f"variance floor {planted['var_floor']:.3e} (per-period Sharpe variance) with this survivor rule; its "
                f"family-aware DSR is not calibrated by this study"
                if met else "tighten the survivor rule in a new study before any real campaign; never a looser bar")
    return met, reason, decision


def plant_report(cfg: dict, calibration: dict, results: dict) -> dict:
    """The plant's three numbers, kept apart: the nominal target, the calibration estimate and the realized
    assessment distribution."""
    plants = calibration['plants']
    sample = [p['calibration']['sample_sharpe'] for p in plants]
    realized = np.array([r['planted']['sharpe'] for r in results[label('planted', cfg['planted_n'])]['records']])
    # the check on the frozen kappas' shared calibration error: given the kappas the campaigns are independent
    se = float(realized.std(ddof=1) / math.sqrt(len(realized))) if len(realized) > 1 else None
    return {
        'nominal_sharpe': cfg['planted_sharpe'],
        'calibration_estimate': {
            'identity_sharpe_max_error': max(abs(p['calibration']['identity_sharpe'] - cfg['planted_sharpe'])
                                             for p in plants),
            'sample_sharpe_mean': round(float(np.mean(sample)), 4),
            'sample_sharpe_quantiles': {q: round(v, 4) for q, v in _quantiles(sample).items()},
            'rows_per_candidate': plants[0]['calibration']['rows'],
            'replacement_picks': sum(p['choice'] > 0 for p in plants)},
        'assessment_realized': {'mean': round(float(np.mean(realized)), 4),
                                'median': round(float(np.median(realized)), 4),
                                'quantiles': {q: round(v, 4) for q, v in _quantiles(realized).items()},
                                'mean_minus_nominal': round(float(np.mean(realized)) - cfg['planted_sharpe'], 4),
                                'mean_se': None if se is None else round(se, 4)},
        'kappa_quantiles': _quantiles([p['kappa'] for p in plants]),
    }


CAVEATS = [
    'Zero-edge null (signed-rows-v1): the stationary-bootstrap row path with independent Rademacher signs on each '
    'row\'s overnight and intraday vectors, so every execution-period return has zero conditional mean given all '
    'earlier prices and the overnight x intraday product has zero mean; no candidate or execution timing has an '
    'expected gross edge. It keeps the within-leg cross-asset correlation and the source rows\' magnitudes and '
    'short-horizon clustering; it removes skewness, the leverage effect and the same-day overnight-intraday '
    'correlation. The mean gross Sharpe of the null candidates is reported as a check (0 in expectation).',
    'Dependence stress (the demeaned block bootstrap without the signs) is a diagnostic: not a zero-edge null, never '
    'the FPR certificate and not in the decision.',
    'The variance floors and the plant kappas are frozen from the calibration cohort (a disjoint seed namespace) '
    'before any assessment campaign; the assessment rates and their Clopper-Pearson intervals are conditional on the '
    'frozen floors and the frozen kappas. All 100 kappas come from that one 50-panel cohort, so its estimation error '
    'in the pooled Var(net), E[drag] and E[g] moves every planted candidate\'s true Sharpe together, by a few percent; '
    'the recall interval does not include that shared error. The realized planted mean minus the nominal 1.0, with '
    'its standard error, is the check on it.',
    'The planted edge is return-level (+ kappa x exposure on one candidate), calibrated on the calibration cohort to '
    'a stressed Sharpe of 1.0 with Var(net) + 2 kappa Cov(net, g) + kappa^2 Var(g): a statistical diagnostic of '
    'power, not an executable economic edge. The nominal target, the calibration estimate and the realized '
    'assessment distribution are reported separately; related candidates do not share the edge.',
    'The three assessment configurations share panels and draws (null N = 50 is the first 50 of each N = 200 draw; '
    'planted is null N = 200 plus the plant), so their rates are paired: separate intervals do not make the '
    'differences between them independent.',
    'The CPCV leg is campaign-level: it holds for every candidate or none, so a survivor is not individually '
    'CPCV-validated.',
    'N is the campaign\'s own candidate count. The deployed family-aware rule of discovery-etf-c1 (DSR against the '
    'family\'s cumulative N with the family\'s rows in the Sharpe variance) is not calibrated by this study: a larger '
    'N raises the benchmark only with the variance held fixed, so no lower false-positive rate or recall is claimed '
    'for it.',
    'With 100 campaigns per configuration the 95% interval on a 5% rate runs to about 11%; the decision uses the '
    'point estimates as a screening rule, not 95% assurance.',
]


def assemble(cfg, src, index, dev_index, frozen, calibration, results, timing, at) -> dict:
    assessment = {k: r for k, r in results.items() if r['cohort'] == 'assessment'}
    stress = {k: r for k, r in results.items() if r['cohort'] == 'dependence_stress'}
    met, reason, decision = decide(cfg, assessment)
    rows = len(dev_index)
    big = cfg['planted_n']
    backtests = (cfg['calibration_campaigns'] + cfg['campaigns'] + cfg['stress_campaigns']) * big \
        + timing['plant_backtests']
    try:
        import skfolio
        skv = skfolio.__version__
    except ImportError:
        skv = None
    floor = float(frozen['var_floor'][str(big)])
    return {
        'experiment': EXPERIMENT, 'study': STUDY, 'run_at': at, 'kind': 'gate_study', 'verdict': 'diagnostic',
        'hypothesis_met': met, 'summary': {'verdict_reason': reason, 'decision': decision},
        'spec': cfg, 'spec_match': _spec_match(cfg), 'code_commit': _commit(),
        'versions': {'numpy': np.__version__, 'pandas': pd.__version__, 'skfolio': skv,
                     'python': sys.version.split()[0]},
        'data_version': data.DATA_VERSION,
        'source': {'rows': len(src['rows']), 'first': str(src['rows'][0].date()),
                   'last': str(src['rows'][-1].date()), 'sha256': src['sha256']},
        'calendar': {'first': str(index[0].date()), 'dev_first': str(dev_index[0].date()),
                     'last': str(index[-1].date()), 'rows': len(index), 'dev_rows': rows},
        'frozen': frozen,
        'var_floor': dict(frozen['var_floor']),
        'calibration': calibration,
        'configs': [{k: v for k, v in r.items() if k != 'records'} for r in assessment.values()],
        'plant': plant_report(cfg, calibration, assessment),
        'dependence_stress': {
            'role': 'diagnostic: not a zero-edge null, never the FPR certificate, never in the decision',
            'campaigns': cfg['stress_campaigns'],
            'configs': [{k: v for k, v in r.items() if k != 'records'} for r in stress.values()]},
        'power_table': {
            'frozen_floor': stats.power_table(POWER_NS, POWER_SHARPES, rows, floor),
            'independent_trials': stats.power_table(POWER_NS, POWER_SHARPES, rows, 1 / rows)},
        'min_btl_years': [{'n': n, **{f'{s:g}': round(stats.min_btl(n, s), 2) for s in MINBTL_SHARPES}}
                          for n in POWER_NS],
        'runtime': {'seconds': round(timing['total'], 1),
                    'calibration_floor_seconds': round(timing['calibration_floor'], 1),
                    'calibration_plant_seconds': round(timing['calibration_plant'], 1),
                    'plant_backtests': timing['plant_backtests'],
                    'assessment_seconds': round(timing['assessment'], 1),
                    'stress_seconds': round(timing['stress'], 1),
                    'seconds_per_candidate': round(timing['total'] / backtests, 4)},
        'campaigns': {key: r['records'] for key, r in results.items()},
        'caveats': CAVEATS,
    }


def _spec_match(cfg: dict) -> bool:
    try:
        return cfg == spec()
    except (Exception, SystemExit):
        return False


def _commit() -> str | None:
    try:
        return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=REPO, check=True,
                              capture_output=True, text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def append_trials(res: dict, path: Path, data_fp: str | None, provenance: tuple[str | None, str]) -> None:
    """One row per configuration: the three assessment configurations (they decide) and the two dependence-stress
    configurations (diagnostic). The calibration cohort applies no rule and is not a configuration. Stamped with
    the source returns' fingerprint (#2099); the stamp's ``code_commit`` replaces the unpinned one."""
    cfg = res['spec']
    registry.append_trials([{
                'experiment': EXPERIMENT, 'at': res['run_at'], 'kind': 'gate_study',
                'config': {'mode': r['mode'], 'n_candidates': r['n_candidates'], 'campaigns': r['campaigns'],
                           'cohort': r['cohort'], 'role': r['role'], 'seed': cfg['seed'],
                           'null_generator': cfg['null_generator'],
                           'calibration_campaigns': cfg['calibration_campaigns'],
                           'planted_sharpe': cfg['planted_sharpe'] if r['mode'] == 'planted' else None,
                           'grammar': cfg['grammar'], 'mean_block': cfg['mean_block'],
                           'cost_bps': cfg['cost_bps'], 'check_cost_multiple': cfg['check_cost_multiple'],
                           'borrow': cfg['borrow'], 'dsr_min': cfg['dsr_min']},
                'metric': r['metric'], 'hits': r['hits'], 'rate': r['rate'], 'var_floor': r['var_floor'],
                'frozen_sha256': res['frozen']['sha256'], 'spec_match': res['spec_match'],
                'sr_per_period': None} for r in res['configs'] + res['dependence_stress']['configs']],
        data_fp, provenance, path=path)


def _config_row(r: dict) -> str:
    lg, dg = r['legs'], r['diagnostics']
    diag = lambda key: f"{dg[key]:.0%}" if key in dg else 'n/a'
    return (f"| {r['config']} | {r['metric']} | {r['rate']:.0%} | {r['ci95'][0]:.0%}-{r['ci95'][1]:.0%} | "
            f"{lg['dsr_any']:.0%} | {lg['cpcv_ok']:.0%} | {lg['dsr_any_and_cpcv']:.0%} | "
            f"{r['survivors_per_campaign']['mean']:.2f} | {diag('spa_p_below_5pct')} | {diag('holm_any')} | "
            f"{diag('bh_any')} | {diag('best_t_above_hlz_3')} | {dg['gross_sharpe_mean']:+.3f} |")


def write_markdown(res: dict, path: Path) -> None:
    cfg = res['spec']
    fz = res['frozen']
    header = ['| config | metric | rate | 95% CI | any DSR >= 0.90 | CPCV ok | both | survivors / campaign | '
              'SPA p < 5% | Holm any | BH any | best t > 3 | gross SR |',
              '|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    lines = [
        '# Discovery null calibration (D1)', '', f"**{res['summary']['verdict_reason']}**", '',
        f"Decision (pre-registered): {res['summary']['decision']}.", '',
        f"Zero-edge null {cfg['null_generator']}: a stationary block bootstrap (mean block {cfg['mean_block']:g}) of "
        f"the 11 ETFs' demeaned overnight and intraday rows, cut at {cfg['dev'][1]} (source rows "
        f"{res['source']['first']}..{res['source']['last']}), each leg signed by an independent Rademacher sign, on "
        f"{res['calendar']['dev_rows']} dev rows after {cfg['warmup_rows']} warm-up rows; candidates drawn from "
        f"{cfg['grammar']} ({cfg['grammar_space']} candidates), next_open, {cfg['cost_bps']:g} bp/side and "
        f"{cfg['borrow']:.0%}/yr borrow. Survivor rule: DSR >= {cfg['dsr_min']} with N = every candidate and the "
        f"frozen floor; campaign-level CPCV PBO < {cfg['max_pbo']} and >= {cfg['min_positive_paths']}/9 positive "
        f"paths; both dev halves positive; positive at {cfg['check_cost_multiple']:g}x cost.", '',
        f"Cohorts: {fz['cohort']['campaigns']} calibration campaigns (spawn key ({CALIBRATION}, k)) froze the floors "
        f"and kappas (sha256 {fz['sha256'][:16]}) before {cfg['campaigns']} assessment campaigns (spawn key "
        f"({ASSESSMENT}, c)) evaluated them; {cfg['stress_campaigns']} dependence-stress campaigns reuse assessment "
        f"row paths and draws without the signs.", '',
        '## Assessment (decides the hypothesis; the three rates are paired; rates and intervals are conditional on '
        'the frozen floors and kappas)', '', *header]
    lines += [_config_row(r) for r in res['configs']]
    pl = res['plant']
    planted = next(r for r in res['configs'] if r['mode'] == 'planted')['planted']
    est = pl['calibration_estimate']
    real = pl['assessment_realized']
    se = 'n/a' if real['mean_se'] is None else f"{real['mean_se']:.3f}"
    lines += ['', f"Plant (a statistical diagnostic of power, not an executable edge): nominal stressed Sharpe "
              f"{pl['nominal_sharpe']:.2f}; calibration estimate {est['sample_sharpe_mean']:.2f} "
              f"(plain pooled Sharpe over the calibration panels, 5-95% "
              f"{est['sample_sharpe_quantiles']['q5']:.2f} to "
              f"{est['sample_sharpe_quantiles']['q95']:.2f} across the planted candidates); "
              f"realized in assessment mean {real['mean']:.2f}, median "
              f"{real['median']:.2f} (5-95% {real['quantiles']['q5']:.2f} "
              f"to {real['quantiles']['q95']:.2f}); realized mean minus nominal {real['mean_minus_nominal']:+.3f} "
              f"(SE {se}), the check on the frozen kappas' shared calibration error, which the recall interval does "
              f"not include. The planted candidate reached DSR >= 0.90 in "
              f"{planted['dsr_ok']:.0%}, both halves positive in {planted['halves']:.0%}, positive at 2x cost in "
              f"{planted['check']:.0%}, and was the campaign's best in {planted['is_best']:.0%}.", '',
              'Variance floors (per-period Sharpe variance, frozen: the median of the calibration campaigns\' own): ' +
              ', '.join(f"N = {n}: {v:.3e} (annualized Sharpe sd {math.sqrt(v * PPY):.3f})"
                        for n, v in res['var_floor'].items()) +
              f"; independent trials would be 1/rows = {1 / res['calendar']['dev_rows']:.3e}. Assessment own "
              'variances (not used to fit the floor; each campaign\'s DSR uses max(own variance, frozen floor)): ' +
              ', '.join(f"{r['config']} median {r['own_var_quantiles']['q50']:.3e}" for r in res['configs']) + '.',
              '', '## Dependence stress (diagnostic: not a zero-edge null, never the FPR certificate)', '', *header]
    lines += [_config_row(r) for r in res['dependence_stress']['configs']]
    lines.append('')
    for name, table in res['power_table'].items():
        lines += [f'DSR power ({name.replace("_", " ")}): P(DSR >= 0.90) for one candidate of true annualized Sharpe '
                  's over the dev rows', '',
                  '| N | E[max] SR | SR needed | ' + ' | '.join(f's = {s}' for s in table[0]['power']) + ' |',
                  '|---:|---:|---:|' + '---:|' * len(table[0]['power'])]
        lines += [f"| {row['n']} | {row['expected_max_sharpe']:.2f} | {row['sharpe_needed']:.2f} | " +
                  ' | '.join(f'{v:.0%}' for v in row['power'].values()) + ' |' for row in table]
        lines.append('')
    lines += ['MinBTL (years of data below which the best of N skill-less trials is expected to show the Sharpe '
              'by luck):', '', '| N | ' + ' | '.join(f'SR {s:g}' for s in MINBTL_SHARPES) + ' |',
              '|---:|' + '---:|' * len(MINBTL_SHARPES)]
    lines += [f"| {row['n']} | " + ' | '.join(f"{row[f'{s:g}']:.1f}" for s in MINBTL_SHARPES) + ' |'
              for row in res['min_btl_years']]
    lines += ['', f"Runtime: {res['runtime']['seconds']:.0f} s ({res['runtime']['seconds_per_candidate'] * 1000:.1f} "
              f"ms per candidate backtest).", '', '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    path.write_text('\n'.join(lines) + '\n')


# ---------------------------------------------------------------- timing (no data, no results)

def timing_splits(rows: int, n_folds: int = 10, n_test: int = 2):
    """Plain combinatorial splits with CPCV's path ids, no purge: for ``--timing`` and tests when skfolio is not
    installed. The study itself always uses ``cpcv_gate.make_splits``."""
    folds = np.array_split(np.arange(rows), n_folds)
    seen = [0] * n_folds
    splits, path_ids = [], []
    for combo in itertools.combinations(range(n_folds), n_test):
        splits.append((np.concatenate([folds[f] for f in range(n_folds) if f not in combo]), [folds[f] for f in combo]))
        path_ids.append([seen[f] for f in combo])
        for f in combo:
            seen[f] += 1
    return splits, np.asarray(path_ids), seen[0]


def random_source(universe: list[str], start: str, end: str, seed: int = 0) -> dict:
    """A random-walk OHLC panel on business days (about 1% daily vol): a stand-in source with the real shape."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, end)
    k = len(universe)
    on, intra = rng.normal(0, 0.004, (len(idx), k)), rng.normal(0, 0.009, (len(idx), k))
    close = 100 * np.cumprod((1 + on) * (1 + intra), axis=0)
    open_ = np.vstack([np.full((1, k), 100.0), close[:-1]]) * (1 + on)
    frame = lambda a: pd.DataFrame(a, index=idx, columns=universe)
    return {'open': frame(open_), 'high': frame(np.maximum(open_, close)), 'low': frame(np.minimum(open_, close)),
            'close': frame(close), 'volume': frame(np.zeros_like(close))}


def estimate(campaigns: int = 2) -> dict:
    """Run ``campaigns`` campaigns of each phase at full size on a random source into a temporary directory and
    extrapolate each phase to its pre-registered count. Reads no data, writes nothing under lab/results."""
    full = spec()
    cfg = {**full, 'campaigns': campaigns, 'planted_campaigns': campaigns, 'calibration_campaigns': campaigns,
           'stress_campaigns': campaigns}
    source = random_source(cfg['universe'], '2004-01-01', cfg['dev'][1])
    try:
        import skfolio  # noqa: F401
        splits = None
    except ImportError:
        splits = lambda rows: timing_splits(rows, cfg['n_folds'], cfg['n_test_folds'])
    tmp = Path(tempfile.mkdtemp(prefix='discovery-null-timing-'))
    try:
        res = run(cfg, source, tmp, tmp / 'trials.jsonl', splits, log=lambda *_: None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    rt = res['runtime']
    phases = {
        'calibration_floor': rt['calibration_floor_seconds'] / campaigns * full['calibration_campaigns'],
        'calibration_plant': rt['calibration_plant_seconds'] / rt['plant_backtests']
        * full['campaigns'] * full['calibration_campaigns'],
        'assessment': rt['assessment_seconds'] / campaigns * full['campaigns'],
        'stress': rt['stress_seconds'] / campaigns * full['stress_campaigns'],
    }
    overhead = rt['seconds'] - sum(rt[f'{k}_seconds'] for k in phases)
    return {'campaigns_timed_per_phase': campaigns, 'timed_seconds': rt['seconds'],
            'seconds_per_candidate_backtest': rt['seconds_per_candidate'],
            'full_counts': {'calibration_campaigns': full['calibration_campaigns'],
                            'plant_backtests': full['campaigns'] * full['calibration_campaigns'],
                            'assessment_campaigns': full['campaigns'], 'stress_campaigns': full['stress_campaigns']},
            'phase_seconds_estimate': {k: round(v, 0) for k, v in phases.items()},
            'full_seconds_estimate': round(sum(phases.values()) + overhead, 0),
            'splits': 'cpcv_gate.make_splits' if splits is None else 'timing_splits (skfolio not installed)'}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.discovery_null')
    ap.add_argument('--timing', action='store_true',
                    help='time 2 campaigns per phase on random data and extrapolate; reads no data, writes nothing')
    args = ap.parse_args(argv)
    if args.timing:
        print(json.dumps(estimate(), indent=1))
        return
    import skfolio  # noqa: F401  (required: cpcv_gate.make_splits)

    cfg = spec()
    res = run(cfg, load_source(cfg), RESULTS, TRIALS, log=lambda msg: print(msg, flush=True))
    print(res['summary']['verdict_reason'])
    print('Decision:', res['summary']['decision'])


if __name__ == '__main__':
    main()

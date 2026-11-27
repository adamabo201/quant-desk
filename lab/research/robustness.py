"""Robustness diagnostics the gate reports beside its verdict (#2700); neither sets a bar, a verdict, a cap or a kill.

* ``neighbours``: how a configuration's grid neighbours do. A neighbour moves one grid axis one step (the adjacent
  value in sorted order for a numeric axis, in listed order otherwise) and keeps every other parameter. Reported: how
  many there are, the share whose stressed development Sharpe is above 0, their median Sharpe and the configuration's
  own. A selected configuration on an isolated spike shows a low share or a median far below its own Sharpe
  (the parameter-stability check of Pardo 2008, "The Evaluation and Optimization of Trading Strategies").
* ``drawdown_distribution``: the max-drawdown distribution of a return series under a seeded stationary block
  bootstrap (Politis & Romano 1994; ``lab.research.discovery.stats.stationary_bootstrap_indices``), each path as long
  as the series, beside its single historical max drawdown: the median, the 95th percentile depth and the share of
  paths deeper than the history. Drawdowns follow ``lab.research.metrics.max_drawdown`` (negative fractions, the
  peak is the running maximum of the path's equity).
* ``random_entry``: does the configuration beat its own exposure with the timing taken away? Each symbol's target
  weight column is rotated, within the development window, by its own seeded random offset (a circular shift), so
  the holding spells keep their lengths, their size paths, the exposure and the turnover, only their dates move;
  each path is re-costed the same way (the caller's ``sharpe_of``). Reported: the configuration's Sharpe, the null's
  median and 95th percentile and the configuration's percentile among the paths (ties count half). Near the median,
  the "edge" is the market exposure; above the 95th percentile, the timing adds something (the random-entry check
  of Aronson 2006, "Evidence-Based Technical Analysis"). A constant book (one spell over the whole window)
  rotates onto itself and scores 0.5.
* ``grid_edge``: the numeric grid axes on which the selected value is the smallest or the largest tested, so the
  best value may lie outside the tested range (a two-value axis is always on its edge).
* ``holdout_returns``: the stored stressed holdout net returns a look already produced, from its full-resolution
  baseline artifact (``lab.research.baselines``), else from the saved equity curve when it was not downsampled. It
  never reruns a strategy, so it is no new look; ``holdout_drawdown`` is the leaderboard's entry point.
"""
from __future__ import annotations

import json
import statistics
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import baselines
from lab.research.discovery.stats import stationary_bootstrap_indices

MEAN_BLOCK = 21  # sessions: about a trading month, so volatility clusters and trends survive the resampling
REPS = 2000
SEED = 2700
NULL_REPS = 200  # random-entry paths: each is one more backtest of the selected configuration
NULL_SEED = 3092


def _axis(values: list) -> list:
    """An axis's values in neighbour order: sorted when every value is a number (bools are labels), else as listed."""
    return sorted(values) if _numeric(values) else list(values)


def _numeric(values: list) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)


def _key(config: dict) -> str:
    return json.dumps(config, sort_keys=True, default=str)


def neighbours(grid: dict[str, list], sharpes: dict[str, float], selected: dict) -> dict:
    """Neighbour statistics of ``selected`` in ``grid``. ``sharpes`` maps ``json.dumps(config, sort_keys=True)`` to
    the configuration's stressed development Sharpe; a neighbour missing from it is left out. With no neighbour (a
    one-configuration grid) the share and median are None."""
    sharpe = sharpes.get(_key(selected))
    found = []
    for name, values in sorted(grid.items()):
        order = _axis(values)
        if name not in selected or selected[name] not in order:
            continue
        i = order.index(selected[name])
        for j in (i - 1, i + 1):
            if 0 <= j < len(order):
                other = _key({**selected, name: order[j]})
                if other in sharpes and sharpes[other] is not None:
                    found.append(float(sharpes[other]))
    median = statistics.median(found) if found else None
    return {'axes': sorted(k for k, v in grid.items() if len(v) > 1), 'n': len(found),
            'share_positive': round(sum(s > 0 for s in found) / len(found), 4) if found else None,
            'median_sharpe': None if median is None else round(median, 4),
            'sharpe': None if sharpe is None else round(float(sharpe), 4)}


def grid_neighbours(grid: dict[str, list], rows: list[dict]) -> dict[str, dict]:
    """``neighbours`` of every row's configuration, keyed like ``sharpes``; the last row of a configuration wins."""
    sharpes = {_key(row['config']): row.get('sharpe') for row in rows if isinstance(row.get('config'), dict)}
    return {key: neighbours(grid, sharpes, json.loads(key)) for key in sharpes}


def grid_edge(grid: dict[str, list], selected: dict) -> list[str]:
    """The numeric axes of ``grid`` with at least two values on which ``selected`` takes the smallest or the largest
    value; a non-numeric axis, a one-value axis or an axis ``selected`` does not set is never flagged."""
    return sorted(name for name, values in grid.items()
                  if _numeric(values) and len(set(values)) > 1 and name in selected
                  and selected[name] in (min(values), max(values)))


def random_entry(target: pd.DataFrame, sharpe_of: Callable[[pd.DataFrame], float], start: str, end: str | None, *,
                 reps: int = NULL_REPS, seed: int = NULL_SEED) -> dict | None:
    """The random-entry null of ``target`` (dates x symbols weights; deterministic for a seed): ``sharpe_of`` gives
    the development Sharpe of a target, the rows inside [start, end] are rotated per symbol, rows outside are kept.
    None when the window has fewer than two rows."""
    rows = target.index[(target.index >= pd.Timestamp(start)) & ((target.index <= pd.Timestamp(end)) if end else True)]
    if len(rows) < 2:
        return None
    rng = np.random.default_rng(seed)
    inside = target.loc[rows].to_numpy(dtype=float)
    own = float(sharpe_of(target))
    null = []
    for _ in range(reps):
        shifts = rng.integers(1, len(rows), size=inside.shape[1])
        moved = target.copy()
        moved.loc[rows] = np.column_stack([np.roll(inside[:, j], k) for j, k in enumerate(shifts)])
        null.append(float(sharpe_of(moved)))
    paths = np.array(null)
    return {'sharpe': round(own, 4), 'null_median': round(float(np.median(paths)), 4),
            'null_p95': round(float(np.quantile(paths, 0.95)), 4),
            'percentile': round(float(((paths < own).sum() + 0.5 * (paths == own).sum()) / reps), 4),
            'reps': reps, 'seed': seed}


def path_drawdowns(returns: np.ndarray) -> np.ndarray:
    """Max drawdown of each row of ``returns`` (paths, sessions), as ``metrics.max_drawdown`` computes one."""
    equity = np.cumprod(1 + returns, axis=1)
    return (equity / np.maximum.accumulate(equity, axis=1) - 1).min(axis=1)


def drawdown_distribution(r: pd.Series, *, mean_block: float = MEAN_BLOCK, reps: int = REPS,
                          seed: int = SEED) -> dict | None:
    """The bootstrap max-drawdown distribution of ``r`` (deterministic for a seed); None for fewer than two returns."""
    x = r.dropna().to_numpy(dtype=float)
    if len(x) < 2:
        return None
    historical = float(path_drawdowns(x[None, :])[0])
    idx = stationary_bootstrap_indices(len(x), len(x), reps, min(mean_block, len(x)), np.random.default_rng(seed))
    dd = path_drawdowns(x[idx])
    return {'historical': round(historical, 6), 'median': round(float(np.median(dd)), 6),
            'p95': round(float(np.quantile(dd, 0.05)), 6),
            'share_deeper': round(float((dd < historical).mean()), 4),
            'returns': len(x), 'mean_block': mean_block, 'reps': reps, 'seed': seed}


def holdout_returns(holdout: dict, results: Path) -> tuple[pd.Series | None, str, int]:
    """(the stressed holdout net returns, their source, sessions per return) from a stored look: ``baseline`` (the
    full-precision artifact), else ``equity_curve`` (the saved chart curve, 5 decimals; when ``metrics.equity_curve``
    downsampled it, each return spans that many sessions) or None with the reason."""
    if not holdout:
        return None, 'no holdout', 1
    try:
        artifact = baselines.read(holdout.get('baseline'), results / 'baselines')
    except (OSError, ValueError, TypeError, KeyError, baselines.BaselineError):
        artifact = {'status': 'invalid'}
    if artifact.get('status') == 'available':
        rows = artifact['payload']['rows']
        return pd.Series([v for _, v in rows], index=pd.to_datetime([d for d, _ in rows])), 'baseline', 1
    equity, days = holdout.get('equity') or [], (holdout.get('stress') or {}).get('days')
    if len(equity) < 2 or not isinstance(days, int) or days < len(equity):
        return None, 'no stored series', 1
    eq = pd.Series([v for _, v in equity], index=pd.to_datetime([d for d, _ in equity]), dtype=float)
    return eq.div(eq.shift(1).fillna(1.0)) - 1, 'equity_curve', max(1, round(days / len(equity)))


def holdout_drawdown(holdout: dict, results: Path) -> dict:
    """``drawdown_distribution`` of a stored holdout look's stressed returns, with its source. On a downsampled
    curve the mean block is scaled to the same ``MEAN_BLOCK`` sessions, never below one return (#2715: a curve
    spanning more than ``MEAN_BLOCK`` sessions per point), and ``historical`` is the curve's own (no deeper than the
    daily max drawdown, which stays the row's ``holdout_max_dd``)."""
    series, source, step = holdout_returns(holdout, results)
    block = max(1.0, round(MEAN_BLOCK / step, 2))
    dist = drawdown_distribution(series, mean_block=block) if series is not None else None
    if dist is None:
        return {'source': None, 'reason': source}
    return dist | {'source': source, 'sessions_per_return': step}

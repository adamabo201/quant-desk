"""Walk-forward machine learning for the research gate: features, labels and refits with no look-ahead.

A model fitted at row ``i`` (a decision made at that row's close) only sees training rows ``j`` whose label is
fully known by then, ``j + horizon <= i`` (a purge of the label's overlap, López de Prado 2018 ch. 7), and it
predicts rows ``i`` up to the next refit. Nothing here reads data, appends a trial or sets a verdict: the strategies
in ``lab/strategies/ml.py`` call it and the registry runs them like any other strategy.

scikit-learn is a research-only dependency (``requirements-research.txt``); ``model('gbrt')`` imports it lazily, so
the service image, which never runs these strategies, does not need it.
"""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd

GBRT_DEFAULTS = {'max_iter': 200, 'learning_rate': 0.05, 'min_samples_leaf': 100, 'l2_regularization': 1.0}


class LinearModel:
    """Ordinary least squares with an intercept (numpy only): the linear control arm a tree model must beat."""

    def fit(self, x: np.ndarray, y: np.ndarray) -> 'LinearModel':
        design = np.column_stack([np.ones(len(x)), x])
        self.coef_, *_ = np.linalg.lstsq(design, y, rcond=None)
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.column_stack([np.ones(len(x)), x]) @ self.coef_


def model(name: str, **params) -> Callable[[], object]:
    """A factory of unfitted estimators: 'linear' (``LinearModel``) or 'gbrt' (scikit-learn's histogram gradient
    boosting, deterministic: no early stopping, no subsampling, fixed seed). ``params`` override ``GBRT_DEFAULTS``."""
    if name == 'linear':
        return LinearModel
    if name == 'gbrt':
        from sklearn.ensemble import HistGradientBoostingRegressor
        settings = {**GBRT_DEFAULTS, **params}
        return lambda: HistGradientBoostingRegressor(early_stopping=False, random_state=0, **settings)
    raise ValueError(f'unknown model {name!r}')


def xs_rank(frame: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional rank of each row mapped to [-0.5, 0.5] (Gu, Kelly & Xiu 2020): only the ordering counts."""
    n = frame.notna().sum(axis=1)
    ranks = frame.rank(axis=1, method='average')
    return ranks.sub(1).div((n - 1).where(n > 1), axis=0).sub(0.5)


def _stack(features: dict[str, pd.DataFrame], rows: np.ndarray) -> np.ndarray:
    """(len(rows) * symbols, features) design matrix, row-major by row then symbol."""
    return np.stack([frame.to_numpy(float)[rows].reshape(-1) for frame in features.values()], axis=1)


def walk_forward(features: dict[str, pd.DataFrame], label: pd.DataFrame, decide: np.ndarray, sample: np.ndarray,
                 horizon: int, refit_every: int, min_train: int, make_model: Callable[[], object],
                 train_rows: int | None = None, allow_nan: bool = False) -> pd.DataFrame:
    """Predictions on the ``decide`` rows from models refitted every ``refit_every`` rows (at the first decision row
    at least that far from the last fit), each trained on the ``sample`` rows ``j`` with ``j + horizon <= i`` (and
    ``j > i - train_rows`` for a rolling window). A design row with a missing label is dropped, and one with a
    missing feature too unless ``allow_nan`` (tree models split on missing values). A fit on fewer than
    ``min_train`` sample rows with data (dates, not design rows, so the bar never depends on how many symbols
    later list) leaves its rows unpredicted (NaN). Every frame shares ``label``'s index and columns."""
    index, columns = label.index, label.columns
    out = np.full(label.shape, np.nan)
    y_all = label.to_numpy(float)
    rows = np.flatnonzero(decide)
    fitted, last = None, None
    for i in rows:
        if last is None or i - last >= refit_every:
            last = i
            lo = 0 if train_rows is None else max(0, i - train_rows + 1)
            train = np.flatnonzero(sample[lo:i - horizon + 1]) + lo if i - horizon + 1 > lo else np.array([], int)
            x, y = _stack(features, train), y_all[train].reshape(-1)
            keep = np.isfinite(y) & (np.isfinite(x).all(axis=1) if not allow_nan else np.isfinite(x).any(axis=1))
            dates = keep.reshape(len(train), -1).any(axis=1).sum() if len(train) else 0
            fitted = make_model().fit(x[keep], y[keep]) if dates >= min_train else None
        if fitted is None:
            continue
        x = _stack(features, np.array([i]))
        ok = np.isfinite(x).all(axis=1) if not allow_nan else np.isfinite(x).any(axis=1)
        if ok.any():
            out[i, ok] = fitted.predict(x[ok])
    return pd.DataFrame(out, index=index, columns=columns)


def every(n_rows: int, step: int) -> np.ndarray:
    """The rows ``lab.strategies.library._every`` keeps: 0, step, 2*step, ..."""
    return np.arange(n_rows) % max(step, 1) == 0

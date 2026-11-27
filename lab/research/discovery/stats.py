"""Multiple-testing statistics for discovery campaigns (#614, #615).

* Deflated Sharpe with an explicit N and a variance floor (Bailey & López de Prado 2014). ``expected_max_sr`` has the
  signature registry tightening (#623) moves into ``lab.research.metrics``: both arguments can only raise the benchmark.
* The DSR power table (the chance one candidate of a given true Sharpe clears DSR >= 0.90) and MinBTL, the minimum
  backtest length (Bailey, Borwein, López de Prado & Zhu 2014).
* Hansen's (2005) test for superior predictive ability, with the stationary bootstrap (Politis & Romano 1994).
* Holm (1979) and Benjamini-Hochberg (1995) corrections, the Harvey-Liu-Zhu (2016) hurdles, and Clopper-Pearson
  intervals for campaign rates.

Per-period Sharpes throughout (mean / sd of daily returns), as ``lab.research.metrics`` stores them in trial rows.
"""
from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

from lab.research import metrics

N = NormalDist()
EULER = metrics.EULER


# ---------------------------------------------------------------- deflated Sharpe

def expected_max_z(n_trials: int) -> float:
    """E[max of n skill-less standardized Sharpes], the Bailey & López de Prado (2014) approximation:
    (1 - gamma) Z^-1(1 - 1/N) + gamma Z^-1(1 - 1/(N e)); 0 for N < 2."""
    if n_trials < 2:
        return 0.0
    return (1 - EULER) * N.inv_cdf(1 - 1 / n_trials) + EULER * N.inv_cdf(1 - 1 / (n_trials * math.e))


def expected_max_sr(trial_srs, n_trials: int | None = None, var_floor: float | None = None) -> float:
    """Expected maximum per-period Sharpe among N skill-less trials whose Sharpes vary like ``trial_srs``.

    N = max(n_trials, len(trial_srs)) (never fewer than the Sharpes given); the variance is the sample variance
    (ddof 1) of ``trial_srs``, raised to ``var_floor`` when that is larger (the floor alone with fewer than two
    Sharpes). Without either argument it equals ``lab.research.metrics.expected_max_sr``.
    """
    n_given = len(trial_srs)
    srs = metrics.finite_srs(trial_srs)  # a None or nonfinite Sharpe counts in N, not the variance (#2113)
    if n_trials is not None and (isinstance(n_trials, bool) or not isinstance(n_trials, (int, np.integer))
                                 or n_trials < 1):
        raise ValueError(f'n_trials must be a positive int, not {n_trials!r}')
    if var_floor is not None and (isinstance(var_floor, bool) or not isinstance(var_floor, (int, float))
                                  or not math.isfinite(var_floor) or var_floor < 0):
        raise ValueError(f'var_floor must be a finite number >= 0, not {var_floor!r}')
    n = n_given if n_trials is None else max(int(n_trials), n_given)
    if n < 2:
        return 0.0
    var = float(np.var(srs, ddof=1)) if len(srs) >= 2 else 0.0
    if var_floor is not None and var_floor > var:
        var = float(var_floor)
    return math.sqrt(var) * expected_max_z(n)


def dsr(r: pd.Series, trial_srs, n_trials: int | None = None, var_floor: float | None = None) -> float:
    """Deflated Sharpe Ratio: ``lab.research.metrics.psr`` of ``r`` against ``expected_max_sr``."""
    return metrics.psr(r, expected_max_sr(trial_srs, n_trials, var_floor))


def per_period_sharpes(x: np.ndarray) -> np.ndarray:
    """Column-wise mean / sd (ddof 1); 0 for a column with zero variance (as ``lab.research.metrics.summary``)."""
    x = np.asarray(x, dtype=float)
    sd = x.std(axis=0, ddof=1)
    return np.divide(x.mean(axis=0), sd, out=np.zeros(x.shape[1]), where=sd > 0)


# ---------------------------------------------------------------- power and minimum backtest length

def dsr_threshold(sr_star: float, rows: int, dsr_min: float = 0.90) -> float:
    """The smallest per-period Sharpe estimate whose PSR against ``sr_star`` reaches ``dsr_min`` with normal returns
    (skew 0, kurtosis 3: PSR = Phi((s - s*) sqrt(rows - 1) / sqrt(1 + s^2 / 2)))."""
    z = N.inv_cdf(dsr_min)
    f = lambda s: (s - sr_star) * math.sqrt(rows - 1) - z * math.sqrt(1 + s * s / 2)
    lo, hi = sr_star - 1.0, sr_star + 1.0
    while f(hi) < 0:
        hi += 1.0
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f(mid) < 0 else (lo, mid)
    return hi


def dsr_power(sr_annual: float, n_trials: int, rows: int, var: float, dsr_min: float = 0.90,
              ppy: int = 252) -> float:
    """P(DSR >= dsr_min) for one candidate with true annualized Sharpe ``sr_annual`` over ``rows`` daily returns,
    deflated by N trials of per-period Sharpe variance ``var``. Normal returns; the estimate is N(s, (1 + s^2/2) /
    rows) per period (Lo 2002)."""
    s = sr_annual / math.sqrt(ppy)
    need = dsr_threshold(math.sqrt(var) * expected_max_z(n_trials), rows, dsr_min)
    return 1 - N.cdf((need - s) / math.sqrt((1 + s * s / 2) / rows))


def power_table(ns, sharpes, rows: int, var: float, dsr_min: float = 0.90, ppy: int = 252) -> list[dict]:
    """One row per N: the expected maximum skill-less annualized Sharpe, the annualized Sharpe estimate needed for
    DSR >= dsr_min, and the power at each true annualized Sharpe."""
    out = []
    for n in ns:
        star = math.sqrt(var) * expected_max_z(n)
        out.append({'n': int(n), 'expected_max_sharpe': round(star * math.sqrt(ppy), 4),
                    'sharpe_needed': round(dsr_threshold(star, rows, dsr_min) * math.sqrt(ppy), 4),
                    'power': {f'{s:g}': round(dsr_power(s, n, rows, var, dsr_min, ppy), 4) for s in sharpes}})
    return out


def min_btl(n_trials: int, sr_annual: float) -> float:
    """Minimum backtest length in years (Bailey, Borwein, López de Prado & Zhu 2014): the length below which the
    best of N skill-less configurations is expected to show an annualized Sharpe of ``sr_annual`` by luck,
    (E[max_N] / SR)^2 with E[max_N] the standardized expected maximum (``expected_max_z``)."""
    return (expected_max_z(n_trials) / sr_annual) ** 2


# ---------------------------------------------------------------- bootstrap and SPA

def stationary_bootstrap_indices(n_source: int, length: int, reps: int, mean_block: float,
                                 rng: np.random.Generator) -> np.ndarray:
    """``reps`` stationary-bootstrap paths (Politis & Romano 1994) of ``length`` row indices into ``n_source`` rows:
    each path starts at a uniform row; each next row continues the block (previous + 1, wrapping circularly) with
    probability 1 - 1/mean_block, else starts a new block at a uniform row. Shape (reps, length)."""
    if n_source < 1 or length < 1 or reps < 1 or mean_block < 1:
        raise ValueError('n_source, length, reps and mean_block must be positive')
    p = 1.0 / mean_block
    first = rng.integers(0, n_source, reps)
    new = rng.random((reps, length - 1)) < p
    starts = rng.integers(0, n_source, (reps, length - 1))
    idx = np.empty((reps, length), dtype=np.int64)
    idx[:, 0] = first
    for t in range(1, length):
        idx[:, t] = np.where(new[:, t - 1], starts[:, t - 1], (idx[:, t - 1] + 1) % n_source)
    return idx


def bootstrap_means(x: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Column means of ``x`` resampled along each path of ``idx``: (reps, columns)."""
    reps, length = idx.shape
    n = x.shape[0]
    counts = np.bincount((idx + n * np.arange(reps)[:, None]).ravel(), minlength=reps * n).reshape(reps, n)
    return counts @ x / length


def spa(x, reps: int = 1000, mean_block: float = 5, rng: np.random.Generator | None = None) -> dict:
    """Hansen (2005) SPA test that the best of K models beats the benchmark (H0: every model's mean <= 0).

    ``x`` is (T, K): each model's per-period performance relative to the benchmark (net returns against cash here).
    Studentized by the bootstrap standard deviation; models with zero variance are left out. Returns the statistic
    and the lower, consistent and upper p-values (p_lower <= p_consistent <= p_upper; the consistent one is the test,
    insensitive to adding poor models). Each p is the share of bootstrap statistics at or above the observed one
    (Davison & Hinkley 1997, ch. 4): the same as Hansen's strict count when the statistic is positive (a tie has
    probability zero), and 1 when every model loses and the statistic clips to 0, where the test cannot reject."""
    x = np.asarray(x, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    n, k = x.shape
    rng = rng if rng is not None else np.random.default_rng()
    boot = bootstrap_means(x, stationary_bootstrap_indices(n, n, reps, mean_block, rng))
    dbar = x.mean(axis=0)
    omega = math.sqrt(n) * boot.std(axis=0)
    ok = omega > 1e-15
    if not ok.any():
        return {'stat': 0.0, 'p_lower': 1.0, 'p_consistent': 1.0, 'p_upper': 1.0, 'models': k, 'used': 0}
    dbar, omega, boot = dbar[ok], omega[ok], boot[:, ok]
    t = math.sqrt(n) * dbar / omega
    stat = max(float(t.max()), 0.0)
    keep = t >= -math.sqrt(2 * math.log(math.log(n)))
    centre = {'lower': np.maximum(dbar, 0.0), 'consistent': np.where(keep, dbar, 0.0), 'upper': dbar}
    out = {'stat': stat, 'models': k, 'used': int(ok.sum())}
    for name, g in centre.items():  # a draw tying the statistic counts (>=): at stat 0 every clipped draw ties, p = 1
        tb = np.maximum((math.sqrt(n) * (boot - g) / omega).max(axis=1), 0.0)
        out[f'p_{name}'] = float(np.mean(tb >= stat))
    return out


# ---------------------------------------------------------------- p-value corrections and hurdles

def one_sided_p(t) -> np.ndarray:
    """P(Z >= t) for each t-statistic (H0: mean <= 0)."""
    return np.array([1 - N.cdf(float(v)) for v in np.atleast_1d(t)])


def holm(pvalues, alpha: float = 0.05) -> tuple[np.ndarray, np.ndarray]:
    """Holm (1979) step-down: (reject at FWER alpha, adjusted p-values), in the input order."""
    p = np.asarray(pvalues, dtype=float)
    m = len(p)
    order = np.argsort(p, kind='stable')
    adj_sorted = np.minimum(np.maximum.accumulate((m - np.arange(m)) * p[order]), 1.0)
    adj = np.empty(m)
    adj[order] = adj_sorted
    return adj <= alpha, adj


def benjamini_hochberg(pvalues, q: float = 0.05) -> tuple[np.ndarray, np.ndarray]:
    """Benjamini-Hochberg (1995) step-up: (reject at FDR q, adjusted p-values), in the input order."""
    p = np.asarray(pvalues, dtype=float)
    m = len(p)
    order = np.argsort(p, kind='stable')
    raw = p[order] * m / np.arange(1, m + 1)
    adj_sorted = np.minimum(np.minimum.accumulate(raw[::-1])[::-1], 1.0)
    adj = np.empty(m)
    adj[order] = adj_sorted
    return adj <= q, adj


HLZ_T = 3.0  # Harvey, Liu & Zhu (2016): a new factor needs a t-statistic above about 3.0


def hlz_hurdles(n_trials: int, alpha: float = 0.05) -> dict:
    """Two-sided t hurdles for the best of N tests: single test, Bonferroni at N (also Holm's first step), and the
    Harvey-Liu-Zhu t > 3.0 rule."""
    return {'single': N.inv_cdf(1 - alpha / 2), 'bonferroni': N.inv_cdf(1 - alpha / (2 * n_trials)), 'hlz': HLZ_T}


# ---------------------------------------------------------------- campaign rates

def _binom_cdf(k: int, n: int, p: float) -> float:
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k + 1))


def clopper_pearson(k: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact (Clopper-Pearson) two-sided interval for k successes in n trials."""
    def solve(f, lo=0.0, hi=1.0):
        for _ in range(100):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if f(mid) else (lo, mid)
        return (lo + hi) / 2
    lower = 0.0 if k == 0 else solve(lambda p: 1 - _binom_cdf(k - 1, n, p) < alpha / 2)
    upper = 1.0 if k == n else solve(lambda p: _binom_cdf(k, n, p) > alpha / 2)
    return lower, upper

"""Statistical drift tests of a live sleeve's daily returns against its backtest's (beside ``lab.research.drift``'s percentile).

``lab.research.drift`` asks whether the cumulative excess sits under the 5th percentile of same-length holdout windows. That
needs months to bite. These tests read the daily returns and say sooner, each by its own standard rule, whether the
live record behaves like the backtest:

* ``cusum``: Page's one-sided lower CUSUM on the live returns standardised by the backtest's mean and deviation,
  ``S_t = min(0, S_{t-1} + z_t + k)``, alarm when ``S_t <= -h`` (``k`` = 0.5, ``h`` = 5: an average run length of
  about 900 sessions when nothing changed, about 10 after a one-sigma drop in the mean).
* ``ks``: the two-sample Kolmogorov-Smirnov statistic between the live and backtest daily returns, with the
  asymptotic p-value (Kolmogorov's series, the effective sample size ``n m / (n + m)``): a changed shape, not only a
  changed mean.
* ``mean_z``: the live mean against the backtest mean in standard errors (the Sharpe drifting, at the backtest's
  volatility): flagged under ``-Z_FLAG``.
* ``hit_rate``: the share of up days against the backtest's, as a binomial z.
* ``volatility``: the live standard deviation over the backtest's (flagged outside ``[1/VOL_FLAG, VOL_FLAG]``).
* ``drawdown``: the live maximum drawdown over the backtest's; flagged beyond 1.5x (the 2026-09-27 rule for
  etf-tsmom-ls's lift, AGENTS.md).
* ``turnover``: live over backtest turnover when both are given (flagged beyond ``TURNOVER_FLAG``).

Frequency (#3124): the holdout curve a sleeve is compared with is often stored one point about every five sessions, so
its returns are multi-session returns. ``compare`` takes ``spacing``, the backtest's live returns per backtest return
(``spacing_of``: the mean calendar gap of the curve over the live record's); above ``SPACING_TOL`` it puts the backtest on
the live frequency (mean ``(1 + m)^(1/k) - 1``, deviation ``s / sqrt(k)``) for ``cusum``, ``mean_z`` and ``volatility``, and
leaves out ``ks`` and ``hit_rate``, whose distributions depend on the frequency; ``basis`` says which.

``compare`` runs them all: ``verdict`` is ``drift`` when two or more tests flag (one flag alone is ``watch``: with
seven tests, one false flag in a healthy sleeve is common), ``ok`` otherwise, ``too_few`` under ``MIN_N`` live
returns. A monitor only: nothing trades, sizes or kills on it.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

MIN_N = 20
CUSUM_K = 0.5
CUSUM_H = 5.0
KS_ALPHA = 0.01
Z_FLAG = 2.0
VOL_FLAG = 1.5
DD_FLAG = 1.5
TURNOVER_FLAG = 1.5
SPACING_TOL = 1.5  # backtest returns per live return above which the two are not one frequency


def _clean(xs) -> list[float]:
    out = []
    for x in xs or ():
        if isinstance(x, bool):
            continue
        try:
            v = float(x)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v):
            out.append(v)
    return out


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def _sd(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def returns_from_cumulative(series) -> list[float]:
    """Period returns from ``[[at, cumulative return], ...]`` (``alphas.fill_forward`` ``series``); gaps skipped."""
    vals = [1 + v for v in _clean(x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else None for x in series or ())]
    return [b / a - 1 for a, b in zip(vals, vals[1:]) if a > 0]


def returns_from_curve(curve) -> list[float]:
    """Period returns from ``[(day, value), ...]`` (a leaderboard ``holdout_curve``)."""
    vals = _clean(x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else None for x in curve or ())
    return [b / a - 1 for a, b in zip(vals, vals[1:]) if a > 0]


def max_drawdown(returns: Sequence[float]) -> float:
    """The largest peak-to-trough fall of the compounded curve, as a positive fraction."""
    nav = peak = 1.0
    worst = 0.0
    for r in returns:
        nav *= 1 + r
        peak = max(peak, nav)
        worst = max(worst, 1 - nav / peak)
    return worst


def cusum(live: Sequence[float], mu: float, sigma: float, k: float = CUSUM_K, h: float = CUSUM_H) -> dict:
    if sigma <= 0:
        return {'stat': None, 'alarm': None, 'alarm_at': None, 'reason': 'backtest volatility is zero'}
    s, low, at = 0.0, 0.0, None
    for i, r in enumerate(live):
        s = min(0.0, s + (r - mu) / sigma + k)
        low = min(low, s)
        if at is None and s <= -h:
            at = i
    return {'stat': round(s, 4), 'min': round(low, 4), 'alarm': at is not None, 'alarm_at': at, 'h': h, 'k': k}


def ks_pvalue(d: float, n: int, m: int) -> float:
    """Asymptotic two-sample KS p-value: ``Q_KS(sqrt(ne) + 0.12 + 0.11 / sqrt(ne)) d)`` (Stephens' correction)."""
    ne = n * m / (n + m)
    lam = (math.sqrt(ne) + 0.12 + 0.11 / math.sqrt(ne)) * d
    if lam < 1e-3:
        return 1.0
    total = sum(2 * (-1) ** (j - 1) * math.exp(-2 * j * j * lam * lam) for j in range(1, 101))
    return min(1.0, max(0.0, total))


def ks_2samp(a: Sequence[float], b: Sequence[float]) -> dict:
    """The two-sample KS statistic (the largest gap between the empirical CDFs) and its asymptotic p-value."""
    xs, ys = sorted(a), sorted(b)
    n, m = len(xs), len(ys)
    if not n or not m:
        return {'d': None, 'p': None}
    i = j = 0
    d = 0.0
    while i < n and j < m:
        v = min(xs[i], ys[j])
        while i < n and xs[i] <= v:
            i += 1
        while j < m and ys[j] <= v:
            j += 1
        d = max(d, abs(i / n - j / m))
    return {'d': round(d, 6), 'p': round(ks_pvalue(d, n, m), 6)}


def spacing_of(live_days: Sequence[float], curve_days: Sequence[float]) -> float:
    """Backtest returns' length in live returns: the curve's mean calendar gap over the live record's (both as
    ordinal days, in order). 1.0 when either has fewer than two days."""
    def gap(xs):
        xs = list(xs)
        return (xs[-1] - xs[0]) / (len(xs) - 1) if len(xs) > 1 and xs[-1] > xs[0] else None
    g_live, g_curve = gap(live_days), gap(curve_days)
    return round(g_curve / g_live, 3) if g_live and g_curve else 1.0


def compare(live, backtest, *, live_turnover: float | None = None, backtest_turnover: float | None = None,
            backtest_max_dd: float | None = None, spacing: float = 1.0) -> dict:
    """Every test (module doc) of ``live`` returns against ``backtest`` returns, each ``spacing`` live returns long."""
    lv, bt = _clean(live), _clean(backtest)
    out = {'n': len(lv), 'n_backtest': len(bt), 'tests': {}, 'flags': [], 'verdict': 'too_few', 'spacing': spacing}
    if len(lv) < MIN_N or len(bt) < MIN_N:
        out['reason'] = f'needs {MIN_N} live and backtest returns (have {len(lv)} and {len(bt)})'
        return out
    mu, sigma = _mean(bt), _sd(bt)
    rescaled = spacing > SPACING_TOL
    if rescaled:  # put the backtest on the live record's frequency
        mu, sigma = (1 + mu) ** (1 / spacing) - 1, sigma / math.sqrt(spacing)
    out['basis'] = (f'backtest returns span {spacing:g} live returns: mean and deviation rescaled to the live frequency; '
                    'ks and hit_rate left out (their distributions depend on the frequency)' if rescaled
                    else 'one frequency')
    t = out['tests']
    t['cusum'] = cusum(lv, mu, sigma)
    t['ks'] = {'d': None, 'p': None, 'skipped': 'frequency'} if rescaled else ks_2samp(lv, bt)
    se = sigma / math.sqrt(len(lv)) if sigma > 0 else None
    t['mean_z'] = {'live': round(_mean(lv), 8), 'backtest': round(mu, 8),
                   'z': round((_mean(lv) - mu) / se, 4) if se else None}
    p0 = sum(r > 0 for r in bt) / len(bt)
    p1 = sum(r > 0 for r in lv) / len(lv)
    hz = (p1 - p0) / math.sqrt(p0 * (1 - p0) / len(lv)) if 0 < p0 < 1 and not rescaled else None
    t['hit_rate'] = {'live': round(p1, 4), 'backtest': round(p0, 4), 'z': round(hz, 4) if hz is not None else None,
                     **({'skipped': 'frequency'} if rescaled else {})}
    vs = _sd(lv) / sigma if sigma > 0 else None
    t['volatility'] = {'live': round(_sd(lv), 8), 'backtest': round(sigma, 8), 'ratio': round(vs, 4) if vs is not None else None}
    bdd = backtest_max_dd if backtest_max_dd is not None else max_drawdown(bt)
    ldd = max_drawdown(lv)
    t['drawdown'] = {'live': round(ldd, 6), 'backtest': round(bdd, 6), 'ratio': round(ldd / bdd, 4) if bdd > 0 else None}
    if live_turnover is not None and backtest_turnover:
        t['turnover'] = {'live': live_turnover, 'backtest': backtest_turnover, 'ratio': round(live_turnover / backtest_turnover, 4)}
    flags = []
    if t['cusum'].get('alarm'):
        flags.append('cusum')
    if t['ks']['p'] is not None and t['ks']['p'] < KS_ALPHA:
        flags.append('ks')
    if t['mean_z']['z'] is not None and t['mean_z']['z'] < -Z_FLAG:
        flags.append('mean_z')
    if t['hit_rate']['z'] is not None and t['hit_rate']['z'] < -Z_FLAG:
        flags.append('hit_rate')
    if vs is not None and not (1 / VOL_FLAG <= vs <= VOL_FLAG):
        flags.append('volatility')
    if t['drawdown']['ratio'] is not None and t['drawdown']['ratio'] > DD_FLAG:
        flags.append('drawdown')
    if 'turnover' in t and not (1 / TURNOVER_FLAG <= t['turnover']['ratio'] <= TURNOVER_FLAG):
        flags.append('turnover')
    out['flags'] = flags
    out['verdict'] = 'drift' if len(flags) >= 2 else 'watch' if flags else 'ok'
    return out

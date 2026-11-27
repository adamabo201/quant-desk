"""Performance and significance statistics for daily return series.

The Deflated Sharpe Ratio (Bailey & López de Prado, 2014) is the main guard
against overfitting: it asks whether the best Sharpe among N tried
configurations beats what the best of N *skill-less* configurations would show
by luck, given non-normal returns and a finite sample.
"""
from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

N = NormalDist()
EULER = 0.5772156649


def periods_per_year(index: pd.Index) -> int:
    """365 for calendar-day (crypto) series, 252 for exchange days."""
    weekend_share = pd.Series(index.dayofweek).isin([5, 6]).mean() if len(index) else 0
    return 365 if weekend_share > 0.2 else 252


def sharpe(r: pd.Series, ppy: int | None = None) -> float:
    ppy = ppy or periods_per_year(r.index)
    sd = r.std()
    return float(r.mean() / sd * math.sqrt(ppy)) if sd > 0 else 0.0


def max_drawdown(r: pd.Series) -> float:
    equity = (1 + r).cumprod()
    return float((equity / equity.cummax() - 1).min())


def cagr(r: pd.Series, ppy: int | None = None) -> float:
    ppy = ppy or periods_per_year(r.index)
    total = float((1 + r).prod())
    years = len(r) / ppy
    return total ** (1 / years) - 1 if years > 0 and total > 0 else -1.0


def nw_lags(n: int) -> int:
    """Newey & West (1994) plug-in lag count for the Bartlett kernel: floor(4 (n / 100) ^ (2/9))."""
    return int(4 * (n / 100) ** (2 / 9))


def _bartlett_lrv(x: np.ndarray, lags: int) -> float:
    """Newey-West (1987) long-run variance of the demeaned ``x``: Bartlett weights 1 - k / (lags + 1)."""
    n = len(x)
    var = x @ x / n
    for k in range(1, lags + 1):
        var += 2 * (1 - k / (lags + 1)) * (x[k:] @ x[:-k]) / n
    return var


def newey_west_t(r: pd.Series, lags: int | None = None) -> float:
    """HAC t-statistic of the mean (Bartlett kernel)."""
    x = r.to_numpy() - r.mean()
    n = len(x)
    if n < 20:
        return 0.0
    lags = lags if lags is not None else nw_lags(n)
    var = _bartlett_lrv(x, lags)
    return float(r.mean() / math.sqrt(var / n)) if var > 0 else 0.0


HAC_METHOD = 'newey_west_bartlett_effective_n'
AR1_CLIP = 0.97  # the lag-one autocorrelation the Andrews bandwidth reads is clipped here, so it stays finite


def hac_lags(x: np.ndarray) -> int:
    """Bartlett lags for ``effective_n``: the larger of the Newey-West (1994) rule of thumb (``nw_lags``) and the
    Andrews (1991) AR(1) plug-in bandwidth for the Bartlett kernel, floor(1.1447 (a n)^(1/3)) with
    a = 4 rho^2 / ((1 - rho)^2 (1 + rho)^2) and rho the demeaned ``x``'s lag-one autocorrelation (clipped at
    ``AR1_CLIP``); at most n // 2. The plug-in grows with persistence, where the rule of thumb alone stays near
    4 to 8 lags and under-corrects."""
    n = len(x)
    lags = nw_lags(n)
    plain = float(x @ x)
    if n < 3 or plain <= 0:
        return lags
    rho = min(max(float(x[1:] @ x[:-1]) / plain, -AR1_CLIP), AR1_CLIP)
    a = 4 * rho ** 2 / ((1 - rho) ** 2 * (1 + rho) ** 2)
    return min(max(lags, int(1.1447 * (a * n) ** (1 / 3))), n // 2)


def effective_n(r: pd.Series) -> dict:
    """The dependence-adjusted sample size of ``r`` for the PSR (ADR 0042 F): its non-missing count divided by the
    variance ratio, the Newey-West (1987) long-run variance of the returns (Bartlett kernel, ``hac_lags`` lags, the
    code of ``newey_west_t``) over their plain variance. This is Lo's (2002, "The Statistics of Sharpe Ratios")
    non-IID standard error approximated by the mean's long-run-variance ratio; dependence in squared returns, and
    its effect on the skew and kurtosis term, is ignored (negligible at daily Sharpe magnitudes). The ratio is
    floored at 1, so ``n_eff`` is never above n. A finite-lag kernel still under-corrects very persistent
    dependence (smoothed marks, long overlapping returns): this is a minimum correction. An infinite return has no
    variance ratio: it is refused with a ValueError that says so (#3601), not the bare one ``hac_lags`` would raise."""
    x = r.dropna().to_numpy()
    m = len(x)
    if bad := int((~np.isfinite(x)).sum()):
        raise ValueError(f'effective_n: {bad} of {m} returns are infinite; the dependence-adjusted sample size '
                         'needs finite returns (#3601)')
    if m < 20:
        return {'method': HAC_METHOD, 'lags': nw_lags(m) if m else 0, 'variance_ratio': 1.0, 'n': m,
                'n_eff': float(m)}
    x = x - x.mean()
    lags = hac_lags(x)
    plain = float(x @ x / m)
    ratio = max(float(_bartlett_lrv(x, lags)) / plain if plain > 0 else 1.0, 1.0)
    return {'method': HAC_METHOD, 'lags': lags, 'variance_ratio': ratio, 'n': m, 'n_eff': m / ratio}


def psr(r: pd.Series, sr_star: float = 0.0, hac: bool = False) -> float:
    """Probabilistic Sharpe Ratio: P(true per-period SR > sr_star). With ``hac`` (ADR 0042 F) the sample size in its
    standard error is ``effective_n``'s, and the result is the lower of that and the nominal PSR: a smaller n pulls a
    PSR below 0.5 up toward it, so the minimum keeps the adjusted figure never above the nominal one either side of
    ``sr_star``. Without ``hac`` the PSR is exactly as before."""
    n = len(r)
    sd = r.std()
    if n < 20 or sd == 0:
        return 0.0
    sr = r.mean() / sd
    skew, kurt = float(r.skew()), float(r.kurt()) + 3
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr ** 2
    nominal = float(N.cdf((sr - sr_star) * math.sqrt(n - 1) / math.sqrt(max(denom, 1e-12))))
    if not hac:
        return nominal
    root = math.sqrt(max(effective_n(r)['n_eff'] - 1, 0.0))
    return min(nominal, float(N.cdf((sr - sr_star) * root / math.sqrt(max(denom, 1e-12)))))


def finite_srs(trial_srs: list) -> list[float]:
    """The finite Sharpes of ``trial_srs``: the only ones a cross-trial variance may use (#2113)."""
    return [float(x) for x in trial_srs if x is not None and math.isfinite(x)]


def expected_max_sr(trial_srs: list[float | None], n_trials: int | None = None,
                    var_floor: float | None = None) -> float:
    """Expected maximum per-period Sharpe among N skill-less trials whose Sharpes vary like ``trial_srs``.

    By default N = len(trial_srs) and the variance is theirs (unchanged since the first DSR). A trial whose Sharpe is
    None or nonfinite still counts in N, never in the variance (#2113): dropping it would shrink N and raise the DSR,
    and AGENTS.md forbids losing trials to improve a Deflated Sharpe. Callers pass every trial, unfiltered.

    Two optional arguments (#623, for family and synthetic-campaign deflation) can only raise the benchmark, so they
    only tighten a DSR:

    - ``n_trials``: an explicit N for trials that were tested but are not all in ``trial_srs`` (a campaign's manifest
      count). N is ``max(n_trials, len(trial_srs))``, so it never counts fewer trials than the Sharpes given.
    - ``var_floor``: a floor under the cross-trial variance of per-period Sharpes. With fewer than two Sharpes the
      variance is the floor alone (0 without one).
    """
    if n_trials is not None and (isinstance(n_trials, bool) or not isinstance(n_trials, int) or n_trials < 1):
        raise ValueError(f'n_trials must be a positive int, not {n_trials!r}')
    if var_floor is not None and (isinstance(var_floor, bool) or not isinstance(var_floor, (int, float))
                                  or not math.isfinite(var_floor) or var_floor < 0):
        raise ValueError(f'var_floor must be a finite number >= 0, not {var_floor!r}')
    n = len(trial_srs) if n_trials is None else max(n_trials, len(trial_srs))
    if n < 2:
        return 0.0
    finite = finite_srs(trial_srs)
    var = float(np.var(finite, ddof=1)) if len(finite) >= 2 else 0.0
    if var_floor is not None and var_floor > var:
        var = float(var_floor)
    return math.sqrt(var) * ((1 - EULER) * N.inv_cdf(1 - 1 / n) + EULER * N.inv_cdf(1 - 1 / (n * math.e)))


def dsr(r: pd.Series, trial_srs: list[float | None], n_trials: int | None = None, var_floor: float | None = None,
        hac: bool = False) -> float:
    """Deflated Sharpe Ratio. trial_srs are *per-period* Sharpes of every trial; ``n_trials`` and ``var_floor`` (see
    ``expected_max_sr``) can only lower it; ``hac`` (ADR 0042 F) is ``psr``'s."""
    return psr(r, expected_max_sr(trial_srs, n_trials, var_floor), hac=hac)


def alpha_beta(r: pd.Series, bench: pd.Series, ppy: int | None = None) -> dict:
    df = pd.concat([r, bench], axis=1, keys=['r', 'b']).dropna()
    if len(df) < 30 or df['b'].var() == 0:
        return {'alpha_ann': None, 'beta': None, 'alpha_t': None, 'corr': None}
    beta = df['r'].cov(df['b']) / df['b'].var()
    resid = df['r'] - beta * df['b']
    ppy = ppy or periods_per_year(df.index)
    return {'alpha_ann': float(resid.mean() * ppy), 'beta': float(beta),
            'alpha_t': newey_west_t(resid), 'corr': float(df['r'].corr(df['b']))}


def excess_returns(r: pd.Series, rf_annual: pd.Series) -> pd.Series:
    """``r`` minus the risk-free rate earned on the same day: the annual yield ``rf_annual`` (a decimal, by date),
    last value carried, divided by the series' periods per year. NaN where no yield is known yet."""
    rf = rf_annual.dropna().sort_index()
    rf = rf.reindex(rf.index.union(r.index)).ffill().reindex(r.index)
    return r - rf / periods_per_year(r.index)


def excess_summary(r: pd.Series, rf_annual: pd.Series, bench: pd.Series | None = None) -> dict:
    """The gate's statistics on returns above T-bills (ADR 0027): ``summary``'s Sharpe and HAC t of ``r`` minus the
    daily T-bill rate, and alpha, beta and alpha t of that excess on the benchmark's excess."""
    r = r.dropna()
    x = excess_returns(r, rf_annual)
    rf = (r - x).dropna() * periods_per_year(r.index)
    s = summary(x.dropna(), None, None if bench is None else excess_returns(bench.dropna(), rf_annual))
    out = {'basis': 'daily return minus the 13-week T-bill yield / periods per year (ADR 0027)',
           'rf_mean': round(float(rf.mean()), 6) if len(rf) else None, 'rf_days': int(x.notna().sum())}
    return out | {k: s.get(k) for k in ('sharpe', 't_stat', 'alpha_ann', 'beta', 'alpha_t') if k in s}


def summary(r: pd.Series, daily: pd.DataFrame | None = None, bench: pd.Series | None = None) -> dict:
    r = r.dropna()
    ppy = periods_per_year(r.index)
    out = {
        'start': str(r.index[0].date()) if len(r) else None,
        'end': str(r.index[-1].date()) if len(r) else None,
        'days': len(r),
        'cagr': cagr(r, ppy),
        'vol': float(r.std() * math.sqrt(ppy)),
        'sharpe': sharpe(r, ppy),
        'sortino': float(r.mean() / r[r < 0].std() * math.sqrt(ppy)) if (r < 0).sum() > 1 else None,
        'max_dd': max_drawdown(r),
        't_stat': newey_west_t(r),
        'psr': psr(r),
        'hit_rate': float((r[r != 0] > 0).mean()) if (r != 0).any() else None,
        'sr_per_period': float(r.mean() / r.std()) if r.std() > 0 else 0.0,
    }
    out['calmar'] = out['cagr'] / -out['max_dd'] if out['max_dd'] < 0 else None
    if daily is not None:
        d = daily.loc[r.index]
        out['turnover_per_year'] = float(d['turnover'].mean() * ppy)
        out['cost_drag_per_year'] = float(d['cost'].mean() * ppy)
        if 'short' in d:  # the long and the short book, reported separately
            out['avg_long'] = float(d['long'].mean())
            out['avg_short'] = float(d['short'].mean())
            out['borrow_drag_per_year'] = float(d['borrow'].mean() * ppy)
            if 'funding' in d:
                out['funding_drag_per_year'] = float(d['funding'].mean() * ppy)
            out['long_gross_per_year'] = float(d['gross_long'].mean() * ppy)
            out['short_gross_per_year'] = float(d['gross_short'].mean() * ppy)
        out['avg_exposure'] = float(d['exposure'].mean())
        for key in ('funding_source', 'funding_from'):  # which source priced the funding (backtest.run, #359)
            if daily.attrs.get(key):
                out[key] = daily.attrs[key]
    if bench is not None:
        out.update(alpha_beta(r, bench, ppy))
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in out.items()}


def equity_curve(r: pd.Series, points: int = 400) -> list[list]:
    """Downsampled [date, equity] pairs for charts."""
    eq = (1 + r.fillna(0)).cumprod()
    step = max(1, len(eq) // points)
    eq = pd.concat([eq.iloc[::step], eq.iloc[-1:]])
    eq = eq[~eq.index.duplicated()]
    return [[str(i.date()), round(float(v), 5)] for i, v in eq.items()]

"""Black-Scholes-Merton for European options: price, analytic Greeks, implied volatility and put-call parity.

The model and where it breaks are in docs/reference/quant-options.md; tests/quant/test_bsm.py proves each formula
(finite differences, parity, textbook values, limits, monotonicity and convexity).

Conventions: ``t`` in years, ``sigma``, ``r`` (continuously compounded rate) and ``q`` (continuous dividend yield)
as decimals per year. Greeks are per unit change: vega and volga per 1.00 of volatility (divide by 100 for a vol
point), rho per 1.00 of rate, theta per year of calendar time passing (divide by 365 for a day).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

_N = NormalDist()
CALL, PUT = 'call', 'put'


@dataclass(frozen=True)
class Greeks:
    delta: float
    gamma: float
    vega: float
    theta: float
    rho: float
    vanna: float
    volga: float


def _sign(kind: str) -> int:
    if kind == CALL:
        return 1
    if kind == PUT:
        return -1
    raise ValueError(f'unknown option kind {kind!r}')


def _check(s: float, k: float, t: float, sigma: float) -> None:
    if not (s > 0 and k > 0):
        raise ValueError('spot and strike must be positive')
    if t < 0 or sigma < 0:
        raise ValueError('time and volatility must be non-negative')


def forward(s: float, t: float, r: float = 0.0, q: float = 0.0) -> float:
    """Forward price of the underlying for delivery at ``t``: S e^{(r-q)t}."""
    return s * math.exp((r - q) * t)


def d1_d2(s: float, k: float, t: float, sigma: float, r: float = 0.0, q: float = 0.0) -> tuple[float, float]:
    """The two Black-Scholes-Merton arguments; needs ``t > 0`` and ``sigma > 0``."""
    v = sigma * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + sigma * sigma / 2) * t) / v
    return d1, d1 - v


def price(kind: str, s: float, k: float, t: float, sigma: float, r: float = 0.0, q: float = 0.0) -> float:
    """Price of a European call or put. At ``t == 0`` or ``sigma == 0`` the forward is certain, so the price is the
    discounted intrinsic value on the forward (at ``t == 0`` the plain intrinsic value)."""
    w = _sign(kind)
    _check(s, k, t, sigma)
    df = math.exp(-r * t)
    f = forward(s, t, r, q)
    if t == 0 or sigma == 0:
        return df * max(w * (f - k), 0.0)
    d1, d2 = d1_d2(s, k, t, sigma, r, q)
    return df * w * (f * _N.cdf(w * d1) - k * _N.cdf(w * d2))


def greeks(kind: str, s: float, k: float, t: float, sigma: float, r: float = 0.0, q: float = 0.0) -> Greeks:
    """Analytic Greeks of a European call or put; needs ``t > 0`` and ``sigma > 0`` (at either limit a Greek is a
    step or a spike, not a number)."""
    w = _sign(kind)
    _check(s, k, t, sigma)
    if t == 0 or sigma == 0:
        raise ValueError('Greeks need t > 0 and sigma > 0')
    d1, d2 = d1_d2(s, k, t, sigma, r, q)
    dq, dr, sq = math.exp(-q * t), math.exp(-r * t), math.sqrt(t)
    pdf = _N.pdf(d1)
    vega = s * dq * pdf * sq
    return Greeks(
        delta=w * dq * _N.cdf(w * d1),
        gamma=dq * pdf / (s * sigma * sq),
        vega=vega,
        theta=(-s * dq * pdf * sigma / (2 * sq) - w * r * k * dr * _N.cdf(w * d2)
               + w * q * s * dq * _N.cdf(w * d1)),
        rho=w * k * t * dr * _N.cdf(w * d2),
        vanna=-dq * pdf * d2 / sigma,
        volga=vega * d1 * d2 / sigma,
    )


def bounds(kind: str, s: float, k: float, t: float, r: float = 0.0, q: float = 0.0) -> tuple[float, float]:
    """No-arbitrage price bounds of a European option: (discounted intrinsic on the forward, the asset it pays at
    most), i.e. the prices at sigma = 0 and sigma -> infinity."""
    w = _sign(kind)
    lower = math.exp(-r * t) * max(w * (forward(s, t, r, q) - k), 0.0)
    upper = s * math.exp(-q * t) if w == 1 else k * math.exp(-r * t)
    return lower, upper


def implied_vol(kind: str, target: float, s: float, k: float, t: float, r: float = 0.0, q: float = 0.0,
                tol: float = 1e-12, max_iter: int = 200) -> float | None:
    """The volatility at which ``price`` equals ``target``, or None when the target is not strictly inside the
    no-arbitrage bounds (no volatility reproduces it) or ``t <= 0``. Newton steps kept inside a bisection bracket,
    so it converges wherever vega is small too."""
    _check(s, k, t, 0.0)
    lower, upper = bounds(kind, s, k, t, r, q)
    if t <= 0 or not lower < target < upper:
        return None
    lo, hi = 0.0, 1.0
    while price(kind, s, k, t, hi, r, q) < target:
        lo, hi = hi, hi * 2
        if hi > 1e3:
            return None
    sigma = (lo + hi) / 2
    for _ in range(max_iter):
        diff = price(kind, s, k, t, sigma, r, q) - target
        if abs(diff) <= tol * max(1.0, target):
            return sigma
        if diff > 0:
            hi = sigma
        else:
            lo = sigma
        vega = greeks(kind, s, k, t, sigma, r, q).vega
        step = sigma - diff / vega if vega > 0 else -1.0
        sigma = step if lo < step < hi else (lo + hi) / 2
        if hi - lo < 1e-15:
            return sigma
    return sigma


def parity_gap(call: float, put: float, s: float, k: float, t: float, r: float = 0.0, q: float = 0.0) -> float:
    """C - P - (S e^{-qt} - K e^{-rt}): zero for European options with no arbitrage; American puts make it
    negative by the early-exercise premium."""
    return call - put - (s * math.exp(-q * t) - k * math.exp(-r * t))


def implied_forward(call: float, put: float, k: float, t: float, r: float = 0.0) -> float:
    """The forward the market prices from a call and put at one strike: F = K + e^{rt}(C - P)."""
    return k + math.exp(r * t) * (call - put)


def dividend_yield(s: float, f: float, t: float, r: float = 0.0) -> float:
    """The continuous dividend yield a forward implies: q = r - ln(F/S)/t (needs ``t > 0``)."""
    return r - math.log(f / s) / t


def escrowed_spot(s: float, dividends: list[tuple[float, float]], t: float, r: float = 0.0) -> float:
    """Spot less the present value of the cash dividends paid by ``t``, each given as (years from now, amount): the
    escrowed-dividend input to ``price`` with ``q = 0`` for a stock with known discrete dividends."""
    return s - sum(d * math.exp(-r * ti) for ti, d in dividends if 0 < ti <= t)

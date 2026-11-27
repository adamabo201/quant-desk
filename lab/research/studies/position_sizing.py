"""Position sizing for research: empirical Kelly over T-bills, volatility targeting and drawdown circuit breakers.

    position_sizing.size(returns, tbill=0.04, target_vol=0.10, kelly_fraction=0.25, nav_drawdown=0.06)

Research tooling: it sizes nothing the trader holds (``lab/trading/live.py`` owns sizing; a change there is a money-path PR).
It answers what a study should report next to a verdict: how much of the account the measured edge justifies.

* ``kelly``: the continuous-time growth-optimal fraction of the edge over cash, ``(mu - rf) / sigma^2`` (annualised
  from daily returns), shrunk by the standard error of the mean: ``mu`` is replaced by its lower ``z``-sigma bound
  so a noisy edge gets a smaller bet (the empirical Kelly of Thorp's practice), then multiplied by
  ``kelly_fraction`` (quarter Kelly by default). An edge that does not beat T-bills sizes zero: the same bar ADR 0027
  sets for a verdict and ADR 0025's April 2027 rule sets for the money goal.
* ``binary_kelly``: for one prediction-market contract bought at ``price`` with probability ``p``, net of the fee:
  ``f = (p - c) / (1 - c)`` with ``c`` the all-in cost per contract; never negative.
* ``vol_target``: the leverage that brings realised volatility (a ``window``-day lookback, annualised) to
  ``target_vol``, capped at ``max_leverage``.
* ``breaker``: the drawdown circuit breaker: full size above ``soft`` drawdown, scaled linearly to zero at ``hard``,
  zero beyond (the latched kill of AGENTS.md, here as the research analogue).
* ``size``: the smaller of the Kelly and volatility-target fractions, times the breaker, capped at ``max_leverage``.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

ANNUAL = 252
Z_SHRINK = 1.0
MAX_LEVERAGE = 1.0
SOFT_DD, HARD_DD = 0.10, 0.20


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


def kelly(returns: Sequence[float], tbill: float = 0.0, kelly_fraction: float = 0.25, z: float = Z_SHRINK) -> dict:
    r = _clean(returns)
    n = len(r)
    if n < 20:
        return {'fraction': 0.0, 'reason': f'needs 20 returns, have {n}', 'n': n}
    m = sum(r) / n
    var = sum((x - m) ** 2 for x in r) / (n - 1)
    if var <= 0:
        return {'fraction': 0.0, 'reason': 'zero variance', 'n': n}
    mu, sigma2 = m * ANNUAL, var * ANNUAL
    se = math.sqrt(var / n) * ANNUAL
    excess = mu - z * se - tbill
    full = excess / sigma2 if excess > 0 else 0.0
    return {'fraction': full * kelly_fraction, 'full_kelly': full, 'mu': mu, 'mu_lower': mu - z * se, 'sigma': math.sqrt(sigma2),
            'tbill': tbill, 'n': n, 'reason': None if excess > 0 else 'edge does not beat T-bills after shrinkage'}


def binary_kelly(p: float, price: float, fee: float = 0.0, kelly_fraction: float = 0.25) -> float:
    c = price + fee
    if not (0 <= p <= 1) or not (0 < c < 1) or p <= c:
        return 0.0
    return (p - c) / (1 - c) * kelly_fraction


def realized_vol(returns: Sequence[float], window: int = 60) -> float | None:
    r = _clean(returns)[-window:]
    if len(r) < 2:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) * ANNUAL)


def vol_target(returns: Sequence[float], target_vol: float = 0.10, window: int = 60, max_leverage: float = MAX_LEVERAGE) -> float:
    v = realized_vol(returns, window)
    if not v:
        return 0.0
    return min(target_vol / v, max_leverage)


def drawdown(returns: Sequence[float]) -> float:
    nav = peak = 1.0
    for r in _clean(returns):
        nav *= 1 + r
        peak = max(peak, nav)
    return 1 - nav / peak


def breaker(dd: float, soft: float = SOFT_DD, hard: float = HARD_DD) -> float:
    if dd is None or not math.isfinite(dd) or dd < 0:
        return 0.0
    if dd <= soft:
        return 1.0
    if dd >= hard:
        return 0.0
    return (hard - dd) / (hard - soft)


def size(returns: Sequence[float], tbill: float = 0.0, target_vol: float = 0.10, kelly_fraction: float = 0.25,
         nav_drawdown: float | None = None, max_leverage: float = MAX_LEVERAGE, soft: float = SOFT_DD,
         hard: float = HARD_DD) -> dict:
    """The research size (module doc). ``nav_drawdown``: the live drawdown to break on (the returns' own when None)."""
    k = kelly(returns, tbill, kelly_fraction)
    vt = vol_target(returns, target_vol, max_leverage=max_leverage)
    dd = drawdown(returns) if nav_drawdown is None else nav_drawdown
    b = breaker(dd, soft, hard)
    raw = min(k['fraction'], vt)
    return {'fraction': round(min(raw * b, max_leverage), 6), 'kelly': k, 'vol_target': round(vt, 6),
            'drawdown': round(dd, 6), 'breaker': round(b, 6),
            'binding': 'breaker' if b < 1 and raw > 0 else 'kelly' if k['fraction'] <= vt else 'vol_target'}

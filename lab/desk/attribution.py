"""Why a held name moved today, in points: how much of its move the market factors explain and how much is its own.

Reviews kept writing "no news of its own" beside an ETF that simply moved with the market (EEM -2.1% on a hot CPI day
with a firmer dollar). This splits each held stock or ETF's move since the previous close into the part its usual
sensitivity to a few factors explains and the residual, its own move:

* factors: the S&P 500 (SPY), long Treasuries (TLT), the dollar (UUP) and oil (USO), the regime read's own symbols;
* sensitivities: an ordinary least squares fit of the name's last ``WINDOW`` daily returns on the factors' (completed
  sessions only, ``regime.daily_bars``), served only when the fit explains at least ``MIN_R2`` of the variance;
* today: each move is the snapshot's price over its previous close (``regime.live_prices``), the same snapshot set for
  the name and the factors, so the split is internally consistent.

Descriptive only: no forecast, no order input. A factor symbol itself is not split (it is the factor).
"""
from __future__ import annotations

import numpy as np

FACTORS = (('SPY', 'the S&P 500'), ('TLT', 'long Treasuries'), ('UUP', 'the dollar'), ('USO', 'oil'))
WINDOW = 60      # daily returns in the fit
MIN_R2 = 0.3     # a weaker fit is not served: the factors do not describe the name
MIN_MOVE = 0.5   # % moves smaller than this are not split (noise)
OWN_SHARE = 1 / 3  # the residual is "its own" when it is at least this share of the move


def _closes(rows) -> list[float]:
    return [float(r['c']) for r in rows or [] if isinstance(r, dict) and r.get('c')]


def _today(snap) -> float | None:
    """% move since the previous close from a ``live_prices`` snapshot."""
    try:
        p, prev = float(snap['price']), float(snap['prev_close'])
    except (KeyError, TypeError, ValueError):
        return None
    return (p / prev - 1) * 100 if prev > 0 else None


def fit(y: list[float], xs: list[list[float]]) -> tuple[list[float], float] | None:
    """(betas, R²) of daily returns ``y`` on the factor returns ``xs`` (all the same length), with an intercept."""
    Y = np.asarray(y)
    X = np.column_stack([np.ones(len(Y))] + [np.asarray(x) for x in xs])
    coef, *_ = np.linalg.lstsq(X, Y, rcond=None)
    resid = Y - X @ coef
    tot = float(((Y - Y.mean()) ** 2).sum())
    if tot <= 0:
        return None
    return [float(b) for b in coef[1:]], 1 - float((resid ** 2).sum()) / tot


def _returns(closes: list[float]) -> list[float]:
    return [(b / a - 1) * 100 for a, b in zip(closes[:-1], closes[1:])]


def split(symbol: str, bars: dict, live: dict) -> dict | None:
    """One held name's move split into factor contributions and its own, or None when it cannot be (no bars, no
    snapshot, a small move, a weak fit, a factor itself)."""
    if symbol in dict(FACTORS):
        return None
    move = _today(live.get(symbol))
    if move is None or abs(move) < MIN_MOVE:
        return None
    series = {s: _closes(bars.get(s)) for s in [symbol] + [f for f, _ in FACTORS]}
    n = min(len(v) for v in series.values()) - 1
    if n < WINDOW:
        return None
    rets = {s: _returns(v[-(WINDOW + 1):]) for s, v in series.items()}
    today = {f: _today(live.get(f)) for f, _ in FACTORS}
    if any(v is None for v in today.values()):
        return None
    got = fit(rets[symbol], [rets[f] for f, _ in FACTORS])
    if got is None or got[1] < MIN_R2:
        return None
    betas, r2 = got
    parts = [{'factor': f, 'name': name, 'beta': round(b, 2), 'move_pct': round(today[f], 2),
              'points': round(b * today[f], 2)} for (f, name), b in zip(FACTORS, betas)]
    explained = sum(p['points'] for p in parts)
    own = move - explained
    lead = sorted((p for p in parts if abs(p['points']) >= 0.1), key=lambda p: -abs(p['points']))[:2]
    words = ' and '.join(p['name'] for p in lead) or 'the factors'
    verdict = 'mostly its own move' if abs(own) >= abs(move) * (1 - OWN_SHARE) else \
        'partly its own' if abs(own) >= abs(move) * OWN_SHARE else 'moved with the market'
    text = (f'{symbol} {move:+.1f}%: {explained:+.1f} points from {words}, {own:+.1f} its own; {verdict} '
            f'({WINDOW}-day fit, R² {r2:.2f})')
    return {'symbol': symbol, 'move_pct': round(move, 2), 'explained_pts': round(explained, 2), 'own_pts': round(own, 2),
            'verdict': verdict, 'r2': round(r2, 2), 'factors': parts, 'text': text}


def moves(account: dict | None, bars: dict, live: dict, limit: int = 12) -> list[dict]:
    """``split`` for each held stock or ETF (crypto is left out: its factors differ), largest move first."""
    held = []
    for p in (account or {}).get('positions') or []:
        s = p.get('symbol') if isinstance(p, dict) else None
        if s and p.get('asset_class') != 'crypto' and '/' not in s and not s.endswith('USD'):
            held.append(s)
    out = [r for r in (split(s, bars or {}, live or {}) for s in dict.fromkeys(held)) if r]
    return sorted(out, key=lambda r: -abs(r['move_pct']))[:limit]

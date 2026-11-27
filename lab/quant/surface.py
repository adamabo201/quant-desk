"""Vol metrics from one session's recorded option chain (``option_quotes``, lab/data/options_chain.py), computed
with our own models (lab/quant/bsm.py, lab/quant/realized.py) and written to ``vol_metrics``.

Method, per underlying and session (assumptions and limits: docs/reference/quant-options.md "Vol surface"):
1. **Quotes.** A contract counts when it has a two-sided quote with 0 < bid <= ask and a spread at most
   ``MAX_SPREAD`` of the mid; its price is the mid. Time to expiry is calendar days / 365.
2. **Forward and dividend yield per expiry** from put-call parity, ``F = K + e^{rt}(C - P)``, the median over the
   ``PARITY_STRIKES`` strikes nearest spot that have both mids; ``q`` is the yield that forward implies.
3. **Implied vol per strike** from the out-of-the-money option only (puts below the forward, calls at or above), so the
   American early-exercise premium, which sits in in-the-money options, barely enters a European inversion.
4. **ATM vol per expiry**: IV linear in log-moneyness ln(K/F) between the two strikes around the forward.
   **25-delta vols**: the put and call IV linear in their own Black-Scholes delta around ±0.25.
5. **Constant maturities** (``TENORS`` days): ATM total variance (IV² t) linear in t between the two expiries around the
   tenor; skew linear in t. Never extrapolated: a tenor outside the recorded expiries is None.
6. **Dealer gamma**: sum over every recorded contract, in and out of the money, of gamma (at the expiry's smile IV at
   its strike) × open interest × 100 × S² × 1%, calls positive and puts negative: the dollar delta dealers would trade
   for a 1% move **if** customers are net long puts and net short calls (the common convention; an assumption, not an
   observation). Only the recorded expiries (7 to 120 days) and strikes (±15% of spot) enter, and open interest is the
   one last published, which lags the session.

Metrics written (``vol_metrics.metric``): ``spot``, ``rate``, ``atm_iv_<d>d`` for each tenor, ``skew_25d_30d`` (put minus
call IV), ``term_30_90`` (ATM IV 30d / 90d, above 1 = inverted), ``rv_21d`` (Yang-Zhang, ``realized.yang_zhang``),
``vrp_30d`` (30d ATM implied variance minus 21-day realized variance), ``move_30d_pct`` (one-sigma 30-day move,
IV30 × sqrt(30/365)), ``straddle_near_pct`` (the nearest expiry's ATM straddle mid / spot) with ``straddle_near_days``,
``gex_usd_1pct``, and the counts ``contracts`` and ``ivs``.
"""
from __future__ import annotations

import math
import sqlite3
from collections import defaultdict
from datetime import date
from statistics import median

from lab.quant import bsm

MAX_SPREAD = 0.5
PARITY_STRIKES = 5
TENORS = (7, 30, 60, 90)
DELTA = 0.25


def _mid(r: dict) -> float | None:
    b, a = r.get('bid'), r.get('ask')
    if b is None or a is None or not 0 < b <= a:
        return None
    m = (a + b) / 2
    return m if (a - b) <= MAX_SPREAD * m else None


def _interp(x: float, pts: list[tuple[float, float]]) -> float | None:
    """Linear interpolation of y at x over (x, y) points sorted by x; None outside their range."""
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return None


def forward(chain: list[dict], spot: float, t: float, r: float) -> float | None:
    """Median parity forward over the strikes nearest spot that have both a call and a put mid."""
    by_k: dict[float, dict] = defaultdict(dict)
    for row in chain:
        m = _mid(row)
        if m is not None:
            by_k[row['strike']][row['kind']] = m
    pairs = sorted((k for k, v in by_k.items() if len(v) == 2), key=lambda k: abs(k - spot))[:PARITY_STRIKES]
    if not pairs:
        return None
    return median(bsm.implied_forward(by_k[k]['call'], by_k[k]['put'], k, t, r) for k in pairs)


def expiry_smile(chain: list[dict], spot: float, t: float, r: float) -> dict | None:
    """Forward, yield and the out-of-the-money smile of one expiry: [(strike, kind, iv, delta, row)]."""
    f = forward(chain, spot, t, r)
    if f is None or t <= 0:
        return None
    q = bsm.dividend_yield(spot, f, t, r)
    smile = []
    for row in chain:
        k, kind, m = row['strike'], row['kind'], _mid(row)
        if m is None or (kind == 'put') != (k < f):
            continue
        iv = bsm.implied_vol(kind, m, spot, k, t, r, q)
        if iv is not None and iv > 0:
            smile.append((k, kind, iv, bsm.greeks(kind, spot, k, t, iv, r, q).delta, row))
    smile.sort(key=lambda s: s[0])
    return {'f': f, 'q': q, 't': t, 'smile': smile}


def atm_iv(e: dict) -> float | None:
    return _interp(0.0, [(math.log(k / e['f']), iv) for k, _, iv, _, _ in e['smile']])


def delta_iv(e: dict, kind: str) -> float | None:
    """IV at |delta| = DELTA for ``kind``, linear in delta."""
    target = DELTA if kind == 'call' else -DELTA
    pts = sorted((d, iv) for _, k_, iv, d, _ in e['smile'] if k_ == kind)
    return _interp(target, pts)


def smile_at(e: dict, k: float) -> float:
    """The expiry's IV at strike ``k``: linear in log-moneyness between smile strikes, flat beyond its ends. A call and
    a put at one strike share it (put-call parity)."""
    pts = [(math.log(s / e['f']), iv) for s, _, iv, _, _ in e['smile']]
    x = math.log(k / e['f'])
    return pts[0][1] if x <= pts[0][0] else pts[-1][1] if x >= pts[-1][0] else _interp(x, pts)


def gex(expiries: list[dict], spot: float, r: float) -> float:
    """Every recorded contract with open interest, in or out of the money and quoted or not, at its strike's smile IV
    (the open interest carries the gamma, not the quote); a missing open interest counts 0."""
    total = 0.0
    for e in expiries:
        for row in e['chain']:
            oi = row.get('open_interest') or 0
            if not oi:
                continue
            k, kind = row['strike'], row['kind']
            g = bsm.greeks(kind, spot, k, e['t'], smile_at(e, k), r, e['q']).gamma
            total += (1 if kind == 'call' else -1) * g * oi * 100 * spot * spot * 0.01
    return total


def compute(rows: list[dict], day: date, r: float, rv: float | None = None) -> dict[str, float | None]:
    """The metrics of one underlying's session from its ``option_quotes`` rows (see the module doc)."""
    if not rows:
        return {}
    spot = rows[0]['spot']
    by_exp: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_exp[row['expiry']].append(row)
    expiries = []
    for exp, chain in sorted(by_exp.items()):
        days = (date.fromisoformat(exp) - day).days
        e = expiry_smile(chain, spot, days / 365, r)
        if e and e['smile']:
            e['days'], e['chain'] = days, chain
            expiries.append(e)
    out: dict[str, float | None] = {'spot': spot, 'rate': r, 'contracts': float(len(rows)),
                                     'ivs': float(sum(len(e['smile']) for e in expiries))}
    atm = [(e['days'], atm_iv(e)) for e in expiries]
    tv = [(d / 365, iv * iv * d / 365) for d, iv in atm if iv is not None]
    for tenor in TENORS:
        w = _interp(tenor / 365, tv)
        out[f'atm_iv_{tenor}d'] = math.sqrt(w / (tenor / 365)) if w is not None and w > 0 else None
    skews = [(e['days'], p - c) for e in expiries
             if (p := delta_iv(e, 'put')) is not None and (c := delta_iv(e, 'call')) is not None]
    out['skew_25d_30d'] = _interp(30, skews)
    iv30, iv90 = out['atm_iv_30d'], out['atm_iv_90d']
    out['term_30_90'] = iv30 / iv90 if iv30 and iv90 else None
    out['rv_21d'] = rv
    out['vrp_30d'] = iv30 * iv30 - rv * rv if iv30 is not None and rv is not None else None
    out['move_30d_pct'] = iv30 * math.sqrt(30 / 365) if iv30 is not None else None
    out['straddle_near_pct'], out['straddle_near_days'] = None, None
    if expiries:
        near = expiries[0]
        mids = defaultdict(dict)
        for row in near['chain']:
            if (m := _mid(row)) is not None:
                mids[row['strike']][row['kind']] = m
        both = [k for k, v in mids.items() if len(v) == 2]
        if both:
            k = min(both, key=lambda k: abs(k - near['f']))
            out['straddle_near_pct'] = (mids[k]['call'] + mids[k]['put']) / spot
            out['straddle_near_days'] = float(near['days'])
    out['gex_usd_1pct'] = gex(expiries, spot, r)
    return out


def write(con: sqlite3.Connection, day: str, underlying: str, metrics: dict, as_of: str) -> int:
    """Upsert one session's metrics for an underlying; returns rows written."""
    with con:
        con.executemany('INSERT INTO vol_metrics (day, underlying, metric, value, as_of) VALUES (?, ?, ?, ?, ?) '
                        'ON CONFLICT(day, underlying, metric) DO UPDATE SET value = excluded.value, as_of = excluded.as_of',
                        [(day, underlying, k, v, as_of) for k, v in metrics.items()])
    return len(metrics)


def update(con: sqlite3.Connection, day: str, r: float, rvs: dict[str, float | None], as_of: str) -> dict:
    """Compute and write the metrics of every underlying recorded on ``day``. ``rvs``: realized vol per underlying."""
    con.row_factory = sqlite3.Row
    out = {}
    for (u,) in con.execute('SELECT DISTINCT underlying FROM option_quotes WHERE day = ?', (day,)).fetchall():
        rows = [dict(x) for x in con.execute('SELECT * FROM option_quotes WHERE day = ? AND underlying = ?', (day, u))]
        out[u] = write(con, day, u, compute(rows, date.fromisoformat(day), r, rvs.get(u)), as_of)
    return out


def pending(con: sqlite3.Connection) -> list[str]:
    """Session days with recorded quotes for some underlying that has no metrics yet, oldest first."""
    return [d for (d,) in con.execute(
        'SELECT DISTINCT q.day FROM option_quotes q WHERE NOT EXISTS (SELECT 1 FROM vol_metrics m '
        'WHERE m.day = q.day AND m.underlying = q.underlying) ORDER BY q.day')]


def inputs(day: str, underlyings: list[str], bars=None) -> tuple[float, dict[str, float | None]]:
    """(rate, {underlying: 21-day Yang-Zhang realized vol}) as of ``day`` from daily bars (``lab.data.loaders.bars``):
    the rate is the 13-week T-bill yield (Yahoo ^IRX, percent), 0 when unreadable (30-day IVs move about 0.1 vol
    point per 1% of rate); a realized vol that cannot be read is None."""
    from lab.quant import realized
    if bars is None:
        from lab.data import loaders
        bars = loaders.bars
    cut = date.fromisoformat(day)
    try:
        irx = bars('^IRX')['close']
        r = float(irx[irx.index.date <= cut].iloc[-1]) / 100
    except Exception:  # noqa: BLE001 - the rate is a second-order input; the metrics still mean something at 0
        r = 0.0
    rvs: dict[str, float | None] = {}
    for u in underlyings:
        try:
            b = bars(u)
            b = b[b.index.date <= cut].tail(30)
            rvs[u] = float(realized.rolling_vol(b, 21).iloc[-1])
        except Exception:  # noqa: BLE001 - shown as missing, never as a number
            rvs[u] = None
    return r, rvs


def refresh(con: sqlite3.Connection, as_of: str, bars=None) -> dict:
    """Metrics for every recorded day still missing them; {day: {underlying: rows}}."""
    out = {}
    for day in pending(con):
        us = [u for (u,) in con.execute('SELECT DISTINCT underlying FROM option_quotes WHERE day = ?', (day,))]
        r, rvs = inputs(day, us, bars)
        out[day] = update(con, day, r, rvs, as_of)
    return out

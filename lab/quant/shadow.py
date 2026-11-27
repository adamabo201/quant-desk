"""The options shadow book: the pre-registered rules in lab/quant/shadow_rules.toml replayed over every recorded session
(``option_quotes``, ``vol_metrics``), with each day's P&L split into its sources. A simulation, not evidence, never a
balance (AGENTS.md): written to ``option_shadow`` on demand (``main``, ``python -m lab.quant.shadow``), labelled.

Per rule and session (one structure open at a time; one contract per leg; dollars per structure):
- **Entry** at the recorded bid for a sold leg, the ask for a bought one, plus ``fee_per_contract`` per leg.
- **Marks** at the mid. A leg with no two-sided quote that day is marked at Black-Scholes-Merton with its last IV and
  counted in ``stale_marks``.
- **Attribution** from the previous session's Greeks (lab/quant/bsm.py, each leg at its own IV and its expiry's parity
  forward yield): delta x dS, gamma x dS^2 / 2, theta x dt, vega x d(IV); ``residual`` is the mid change the four
  leave unexplained (higher-order terms, smile moves, discrete hedging). With ``hedge`` the position is re-hedged to
  zero delta in shares at each session's spot, paying ``hedge_cost_bp``; the shares' P&L is ``hedge``.
- **Exit** at ``exit_days`` to expiry at the far side of the quote plus fees; a new structure opens the same session.
``costs`` holds every spread and fee paid; ``pnl`` = delta + gamma + theta + vega + residual + hedge - costs.
"""
from __future__ import annotations

import json
import sqlite3
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from lab import paths
from lab.quant import bsm, surface

RULES = paths.SHADOW_RULES
LABEL = 'simulation, not evidence'
FIELDS = ('pnl', 'delta', 'gamma', 'theta', 'vega', 'residual', 'hedge', 'costs')


def load_rules(path: Path = RULES) -> dict:
    return tomllib.loads(path.read_text(encoding='utf-8'))


@dataclass
class Leg:
    symbol: str
    kind: str
    strike: float
    expiry: str
    qty: int                      # contracts, negative when sold
    iv: float
    mid: float


@dataclass
class Position:
    legs: list[Leg]
    expiry: str
    capital: float
    shares: float = 0.0
    opened: str = ''
    entry: dict = field(default_factory=dict)


class Session:
    """One recorded session of one underlying: spot, contracts by symbol, and each expiry's smile."""

    def __init__(self, day: str, rows: list[dict], r: float):
        self.day, self.r = day, r
        self.spot = rows[0]['spot']
        self.rows = {x['symbol']: x for x in rows}
        self.exp: dict[str, dict] = {}
        by = defaultdict(list)
        for x in rows:
            by[x['expiry']].append(x)
        for e, chain in by.items():
            days = (date.fromisoformat(e) - date.fromisoformat(day)).days
            sm = surface.expiry_smile(chain, self.spot, days / 365, r)
            if sm:
                sm['days'] = days
                self.exp[e] = sm

    def t(self, expiry: str) -> float:
        return max((date.fromisoformat(expiry) - date.fromisoformat(self.day)).days, 0) / 365

    def q(self, expiry: str, fallback: float = 0.0) -> float:
        return self.exp[expiry]['q'] if expiry in self.exp else fallback

    def iv_of(self, symbol: str) -> float | None:
        row = self.rows.get(symbol)
        m = surface._mid(row) if row else None
        if m is None:
            return None
        return bsm.implied_vol(row['kind'], m, self.spot, row['strike'], self.t(row['expiry']), self.r,
                               self.q(row['expiry']))

    def pick_expiry(self, rule: dict) -> str | None:
        ok = [(abs(s['days'] - rule['target_days']), e) for e, s in self.exp.items()
              if rule['min_days'] <= s['days'] <= rule['max_days']]
        return min(ok)[1] if ok else None

    def by_strike(self, expiry: str, kind: str, strike: float) -> dict | None:
        c = [x for x in self.rows.values() if x['expiry'] == expiry and x['kind'] == kind and x['strike'] == strike]
        return c[0] if c else None

    def by_delta(self, expiry: str, kind: str, target: float) -> dict | None:
        """The out-of-the-money contract whose delta is nearest ``target`` (a put's target is negative)."""
        sm = [s for s in self.exp[expiry]['smile'] if s[1] == kind]
        return min(sm, key=lambda s: abs(s[3] - target))[4] if sm else None


def _quote(row: dict, qty: int) -> float | None:
    """The price a trade of ``qty`` gets: the bid when selling, the ask when buying."""
    b, a = row.get('bid'), row.get('ask')
    if b is None or a is None or not 0 < b <= a:
        return None
    return b if qty < 0 else a


def _open(rule: dict, s: Session, fee: float) -> tuple[Position, float] | None:
    """The rule's structure on session ``s`` and the costs paid against mids, or None when it cannot be built."""
    e = s.pick_expiry(rule)
    if e is None:
        return None
    f = s.exp[e]['f']
    st = rule['structure']
    if st == 'straddle':
        k = min({x['strike'] for x in s.rows.values() if x['expiry'] == e}, key=lambda k: abs(k - f))
        picks = [(s.by_strike(e, 'call', k), -1), (s.by_strike(e, 'put', k), -1)]
    elif st == 'condor':
        sd, ld = rule['short_delta'], rule['long_delta']
        picks = [(s.by_delta(e, 'put', -sd), -1), (s.by_delta(e, 'call', sd), -1),
                 (s.by_delta(e, 'put', -ld), 1), (s.by_delta(e, 'call', ld), 1)]
    elif st == 'put':
        picks = [(s.by_delta(e, 'put', -rule['short_delta']), -1)]
    else:
        raise ValueError(f'unknown structure {st!r}')
    legs, costs = [], 0.0
    for row, qty in picks:
        if row is None:
            return None
        px, mid, iv = _quote(row, qty), surface._mid(row), s.iv_of(row['symbol'])
        if px is None or mid is None or iv is None:
            return None
        legs.append(Leg(row['symbol'], row['kind'], row['strike'], e, qty, iv, mid))
        costs += abs(px - mid) * 100 + fee
    if len({leg.symbol for leg in legs}) != len(legs):
        return None  # a sparse chain mapped two deltas to one strike: not the structure the rule names
    credit = -sum(leg.qty * leg.mid for leg in legs) * 100
    if st == 'straddle':
        capital = s.spot * 100
    elif st == 'condor':
        width = max(abs(legs[0].strike - legs[2].strike), abs(legs[1].strike - legs[3].strike))
        capital = max(width * 100 - credit, 1.0)
    else:
        capital = legs[0].strike * 100
    return Position(legs, e, capital, opened=s.day, entry={'credit_mid': credit, 'q': s.exp[e]['q']}), costs


def _greeks(leg: Leg, s: Session, q: float):
    return bsm.greeks(leg.kind, s.spot, leg.strike, max(s.t(leg.expiry), 1e-6), leg.iv, s.r, q)


def _mark(leg: Leg, s: Session, q: float) -> tuple[float, float, bool]:
    """(mid, iv, stale) of a leg on session ``s``."""
    row = s.rows.get(leg.symbol)
    m = surface._mid(row) if row else None
    if m is not None:
        iv = s.iv_of(leg.symbol)
        return m, iv if iv is not None else leg.iv, False
    return bsm.price(leg.kind, s.spot, leg.strike, s.t(leg.expiry), leg.iv, s.r, q), leg.iv, True


def _delta_shares(pos: Position, s: Session) -> float:
    return sum(leg.qty * 100 * _greeks(leg, s, s.q(leg.expiry, pos.entry.get('q', 0.0))).delta for leg in pos.legs)


def run_options_rule(rule: dict, sessions: list[Session], fee: float, hedge_bp: float) -> list[dict]:
    out, pos, cum = [], None, 0.0
    prev = None
    for s in sessions:
        day = dict.fromkeys(FIELDS, 0.0)
        day['stale_marks'] = 0
        if pos is not None and prev is not None:
            ds, dt = s.spot - prev.spot, (date.fromisoformat(s.day) - date.fromisoformat(prev.day)).days / 365
            for leg in pos.legs:
                q0 = prev.q(leg.expiry, pos.entry.get('q', 0.0))
                g = _greeks(leg, prev, q0)
                mid, iv, stale = _mark(leg, s, s.q(leg.expiry, q0))
                n = leg.qty * 100
                parts = {'delta': n * g.delta * ds, 'gamma': n * 0.5 * g.gamma * ds * ds, 'theta': n * g.theta * dt,
                         'vega': n * g.vega * (iv - leg.iv)}
                for k, v in parts.items():
                    day[k] += v
                day['residual'] += n * (mid - leg.mid) - sum(parts.values())
                day['stale_marks'] += int(stale)
                leg.mid, leg.iv = mid, iv
            day['hedge'] = pos.shares * ds
        if pos is not None and s.t(pos.expiry) * 365 <= rule['exit_days']:
            for leg in pos.legs:
                row = s.rows.get(leg.symbol)
                px = _quote(row, -leg.qty) if row else None
                day['costs'] += (abs(px - leg.mid) * 100 if px is not None else 0.0) + fee
            day['costs'] += abs(pos.shares) * s.spot * hedge_bp / 1e4
            pos = None
        if pos is None:
            opened = _open(rule, s, fee)
            if opened:
                pos, c = opened
                day['costs'] += c
        if pos is not None and rule.get('hedge'):
            target = -_delta_shares(pos, s)
            day['costs'] += abs(target - pos.shares) * s.spot * hedge_bp / 1e4
            pos.shares = target
        day['pnl'] = sum(day[k] for k in ('delta', 'gamma', 'theta', 'vega', 'residual', 'hedge')) - day['costs']
        cum += day['pnl']
        out.append({'day': s.day, 'rule': rule['id'], **day, 'cum_pnl': cum,
                    'capital': pos.capital if pos else None, 'open': int(pos is not None),
                    'detail': json.dumps({'legs': [[leg.symbol, leg.qty] for leg in pos.legs]} if pos else {})})
        prev = s
    return out


def run_signal_rule(rule: dict, days: list[tuple[str, float, float | None]], hedge_bp: float) -> list[dict]:
    """``days``: (day, spot, signal) in order. Holds one share's worth (100% of capital = spot) for the next session
    when the signal is at or above the ``quantile`` of its own earlier history (``min_history`` sessions)."""
    out, held, cum, hist = [], False, 0.0, []
    for i, (d, spot, sig) in enumerate(days):
        row = dict.fromkeys(FIELDS, 0.0)
        if held and i:
            row['delta'] = (spot - days[i - 1][1]) / days[i - 1][1]
        want = False
        if sig is not None and len(hist) >= rule['min_history']:
            cut = sorted(hist)[min(int(rule['quantile'] * len(hist)), len(hist) - 1)]
            want = sig >= cut
        if want != held:
            row['costs'] = hedge_bp / 1e4
            held = want
        if sig is not None:
            hist.append(sig)
        row['pnl'] = row['delta'] - row['costs']
        cum += row['pnl']
        out.append({'day': d, 'rule': rule['id'], **row, 'stale_marks': 0, 'cum_pnl': cum, 'capital': 1.0,
                    'open': int(held), 'detail': json.dumps({'signal': sig})})
    return out


def replay(con: sqlite3.Connection, rules: dict | None = None) -> dict[str, list[dict]]:
    """Every rule over every recorded session of the rules' underlying."""
    rules = rules or load_rules()
    u = rules['underlying']
    con.row_factory = sqlite3.Row
    days = [d for (d,) in con.execute('SELECT DISTINCT day FROM option_quotes WHERE underlying = ? ORDER BY day', (u,))]
    metric = {(d, m): v for d, m, v in con.execute(
        "SELECT day, metric, value FROM vol_metrics WHERE underlying = ? AND metric IN ('rate', 'vrp_30d')", (u,))}
    sessions = [Session(d, [dict(x) for x in con.execute(
        'SELECT * FROM option_quotes WHERE day = ? AND underlying = ?', (d, u))], metric.get((d, 'rate')) or 0.0)
        for d in days]
    out = {}
    for rule in rules['rule']:
        if rule['structure'] == 'underlying':
            out[rule['id']] = run_signal_rule(rule, [(s.day, s.spot, metric.get((s.day, rule['signal'])))
                                                     for s in sessions], rules['hedge_cost_bp'])
        else:
            out[rule['id']] = run_options_rule(rule, sessions, rules['fee_per_contract'], rules['hedge_cost_bp'])
    return out


COLUMNS = ('day', 'rule', *FIELDS, 'stale_marks', 'cum_pnl', 'capital', 'open', 'detail')


def refresh(con: sqlite3.Connection, rules: dict | None = None) -> dict:
    """Replay and replace ``option_shadow`` in one transaction (deterministic: the same recording gives the same rows)."""
    result = replay(con, rules)
    rows = [tuple(r[c] for c in COLUMNS) for rs in result.values() for r in rs]
    with con:
        con.execute('DELETE FROM option_shadow')
        con.executemany(f'INSERT INTO option_shadow ({", ".join(COLUMNS)}) VALUES ({", ".join("?" * len(COLUMNS))})', rows)
    return {k: len(v) for k, v in result.items()}


def summary(rows: list[dict]) -> dict:
    """Sessions, total P&L and its split, worst drawdown of the cumulative P&L, the share explained by the Greeks."""
    if not rows:
        return {'sessions': 0, 'label': LABEL}
    tot = {k: sum(r[k] for r in rows) for k in FIELDS}
    peak, dd = 0.0, 0.0
    for r in rows:
        peak = max(peak, r['cum_pnl'])
        dd = min(dd, r['cum_pnl'] - peak)
    moved = sum(abs(r[k]) for r in rows for k in ('delta', 'gamma', 'theta', 'vega', 'residual'))
    return {'sessions': len(rows), 'label': LABEL, **tot, 'max_drawdown': dd,
            'residual_share': (sum(abs(r['residual']) for r in rows) / moved) if moved else None,
            'stale_marks': sum(r['stale_marks'] for r in rows), 'open': rows[-1]['open']}


def main(argv=None, bars=None) -> dict:
    """``python -m lab.quant.shadow [db]``: the on-demand build (#3648; the ``vol`` job records the chains only). Writes
    the ``vol_metrics`` of every recorded day still without them (``surface.refresh``, daily bars through ``bars``,
    default ``lab.data.loaders.bars``), replays ``option_shadow`` and prints each rule's ``summary``. ``db``: a desk
    database, default ``lab.core.desk_db.DB``; run it on a copy, never on the trader's file while it runs."""
    import argparse
    from datetime import datetime, timezone

    from lab.core import desk_db
    ap = argparse.ArgumentParser(prog='python -m lab.quant.shadow', description=main.__doc__.split('\n')[0])
    ap.add_argument('db', nargs='?', type=Path, help='desk database (default: lab.core.desk_db.DB)')
    a = ap.parse_args(argv)
    con = desk_db.connect(a.db)
    try:
        metrics = surface.refresh(con, datetime.now(timezone.utc).isoformat(timespec='seconds'), bars)
        refresh(con)
        by_rule = defaultdict(list)
        for r in con.execute('SELECT * FROM option_shadow ORDER BY rule, day'):
            by_rule[r['rule']].append(dict(r))
        out = {'metrics_days': len(metrics), 'rules': {k: summary(v) for k, v in by_rule.items()}}
    finally:
        con.close()
    print(json.dumps(out, indent=1, default=str))
    return out


if __name__ == '__main__':
    main()


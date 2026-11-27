"""Real trading costs per fill and per strategy, against what the research assumes (the cost ledger).

The owner's ask (2026-10-25): a cost ledger for every fill on every venue (fee, spread and slippage against the decision
price), compared with what the backtests assume, flagging any strategy whose edge is gone at real costs, and one cost
figure per strategy on the Desk. ``build()`` is a pure reader: it opens ``ledger.sqlite`` and ``fill_quality.sqlite``
read-only, reads the experiments' TOML, ``results/cash_hurdle.json`` and the fill-NAV valuations, and returns a dict.
It places, sizes and cancels nothing and calls no broker, venue or network; nothing in the trader or the gate reads it.

Per fill (all in USD, and in basis points of the fill's notional ``|qty| x price``; positive is a cost)
    ``fee``: the fee the venue reported (Alpaca's CFEE/FEE activities joined to the fill, ``ledger.fill_fees``; Kalshi's
        ``fee_cost``; Bybit's own fee), else the ledger's estimate (Alpaca crypto 25 bp, equities 0), with its basis;
        a fee the venue did not report (the ledger's ``fee`` NULL) is 0 with the basis ``omitted``, never ``reported``.
    ``impact``: the fill against the MAINNET mid at the fill's time (``lab.marketdata.fills``: the half-spread crossed
        plus any impact). Null when the mid was unavailable, stale or in other units.
    ``shortfall``: the fill against the decision price the order's own record carries (``fill_meta.split_ref_price``:
        an Alpaca split record's ``ref_price``, a Kalshi demo order's ``decision_price``), Perold's implementation
        shortfall. A Kalshi NO purchase is booked by the ledger as a YES sale at the YES price while its signal price is
        the NO price (and a NO exit's bid likewise), so those decision prices are turned into YES terms (``1 - p``) first.
    ``delay``: shortfall minus impact, the market's move between the decision and the fill.

Every venue's shortfall is computed, Alpaca crypto and ``crypto-trend-basket`` included: #321 (execution cost per
venue) was closed as superseded by this table, so its blinding no longer applies here.

Per strategy (each fill split by its ``fill_alloc`` fractions; the part no owner explains goes to ``unattributed``,
a probe's to ``probe``; Bybit fills, which have no attribution source yet, go to ``<tag> (bybit)``; each of those names
is a non-sleeve row of ``lab/desk/sleeves.py``, which gives every name here its state)
    ``cost_bp``: the cost per side comparable with the backtest's ``cost_bps``: fee plus impact for a strategy the
        backtest trades at the next open (the price it charges costs against is the market at the fill, so the
        overnight move is already in its returns), fee plus shortfall for one the backtest trades at the decision
        price (``execution = 'close'``) and for the Kalshi scanners (their scorecards are priced at the signal price).
        Without that measure it falls back to fee plus impact, else to the fee alone, and ``basis`` says which.
    ``assumed_bp``: the experiment's ``stress_cost_bps``, the cost its holdout (and so its leaderboard CAGR) was run
        at; ``base_bp`` its ``cost_bps``. A Kalshi scanner's is the fee its scorecard modelled (``fee_model``).
    ``turnover``: the sleeve's traded notional per year over its fill-NAV capital (one side counted per fill, as the
        backtest counts |change in weight|), from its own fills over at least ``MIN_DAYS``.
    ``edge``: ``{assumed, real}``, the holdout return over T-bills (``cash_hurdle``) and that minus
        ``(cost_bp - assumed_bp) x turnover``: the edge left if the backtest had paid what the desk pays.
    ``verdict``: ``edge_gone`` (real edge <= 0), ``no_edge`` (no edge over T-bills even at the assumed cost),
        ``above_assumed`` (costs above the backtest's, edge still positive), ``within`` or ``too_few_fills``
        (fewer than ``MIN_FILLS``). A Kalshi scanner's edge test needs its scorecard and is made by ``attach``.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import tomllib
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from lab.accounting import ledger
from lab.paths import LAB

EXPERIMENTS = LAB / 'experiments'
HURDLE = LAB / 'results' / 'cash_hurdle.json'
MEASURED = ('quote', 'bar_1m', 'given')  # fill-record mid sources that are a mainnet mid in the fill's own units
KALSHI_MISMATCH = 0.25  # a Kalshi fill this far (dollars per contract) from its decision price is a unit mismatch
MIN_FILLS = 5           # fewer fills than this: numbers shown, no verdict
MIN_DAYS = 14           # a turnover needs this many days of the sleeve's own fills
VERDICTS = ('edge_gone', 'no_edge', 'above_assumed', 'within', 'too_few_fills')
VERDICT_TEXT = {'edge_gone': 'edge gone at real costs', 'no_edge': 'no edge over T-bills even at assumed costs',
                'above_assumed': 'costs above the backtest', 'within': 'within the backtest costs',
                'too_few_fills': 'too few fills to judge'}


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _bp(usd, notional) -> float | None:
    return round(1e4 * usd / notional, 2) if usd is not None and notional else None


def _crypto(venue: str, symbol: str) -> bool:
    """Spot crypto: Alpaca's ledger rows spell it BTCUSD or BTC/USD (``ledger._is_crypto``), Bybit's BTC/USDT."""
    symbol = str(symbol or '')
    return (venue == 'alpaca' and ledger._is_crypto(symbol)) or (venue == 'bybit' and '/' in symbol)


def _ro(path: Path) -> sqlite3.Connection | None:
    path = Path(path)
    if not path.exists():
        return None
    con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _has(con, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _records(path: Path | None, keys: set) -> dict:
    """The mainnet fill record's rows by (venue, fill id), for the fills asked for."""
    from lab.marketdata import fills as fq
    con = _ro(path or fq.DB)
    if con is None:
        return {}
    out = {}
    try:
        by_venue = defaultdict(list)
        for venue, fid in keys:
            by_venue[venue].append(fid)
        for venue, ids in by_venue.items():
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                q = f'SELECT * FROM fills WHERE venue=? AND fill_id IN ({",".join("?" * len(chunk))})'
                out.update(((venue, r['fill_id']), dict(r)) for r in con.execute(q, (venue, *chunk)))
    except sqlite3.Error:
        return out
    finally:
        con.close()
    return out


def broker_id(row: dict) -> str:
    """The fill id the mainnet fill record keys a ledger fill by: the broker's own id. A non-legacy account's ledger id
    is scoped ``<account>/<id>`` (``ledger._scoped``: Bybit demo), while ``observe`` records the raw id."""
    fid, account = str(row.get('id')), row.get('account')
    return fid[len(account) + 1:] if account and fid.startswith(account + '/') else fid


def _impact(rec: dict | None, qty: float) -> tuple[float | None, float | None]:
    """(impact USD, modelled fee USD) of one fill from its fill-record row; impact None when not measured."""
    from lab.marketdata import fills as fq
    if not rec:
        return None, None
    fee_model = _f(rec.get('fee_model'))
    slip = _f(rec.get('slippage'))
    if slip is None or rec.get('mid_source') not in MEASURED or fq.mid_stale(rec):
        return None, fee_model
    return slip * abs(qty), fee_model


def _decision(venue: str, side: str, effect: str | None, ref: float | None) -> float | None:
    """The decision price in the fill's own units (Kalshi: YES terms, module doc)."""
    if ref is None or ref <= 0:
        return None
    if venue == 'kalshi' and ((side == 'sell' and effect == 'open') or (side == 'buy' and effect == 'close')):
        return 1.0 - ref
    return ref


def fill_costs(ledger_path: Path | None = None, record_path: Path | None = None) -> tuple[list[dict], dict]:
    """Every ledger fill with its fee, impact, shortfall and delay (module doc), oldest first, and the sources read."""
    con = _ro(ledger_path or ledger.DB)
    if con is None:
        return [], {'ledger': 'missing'}
    try:
        if not _has(con, 'fills'):
            return [], {'ledger': 'no fills table'}
        fees = _has(con, 'fill_fees')
        meta = _has(con, 'fill_meta')
        q = ('SELECT f.id, f.venue, f.symbol, f.side, f.qty, f.price, f.fee, f.at, f.tag, f.account'
             + (', ff.fee_reported' if fees else ', NULL AS fee_reported')
             + (', m.split_ref_price, m.effect' if meta else ', NULL AS split_ref_price, NULL AS effect')
             + ' FROM fills f' + (' LEFT JOIN fill_fees ff ON ff.fill_id = f.id' if fees else '')
             + (' LEFT JOIN fill_meta m ON m.fill_id = f.id' if meta else '') + ' ORDER BY f.at, f.id')
        rows = [dict(r) for r in con.execute(q)]
        alloc = defaultdict(list)
        if _has(con, 'fill_alloc'):
            for r in con.execute('SELECT fill_id, strategy, frac FROM fill_alloc'):
                alloc[r['fill_id']].append((r['strategy'], abs(_f(r['frac']) or 0.0)))
    finally:
        con.close()
    recs = _records(record_path, {(r['venue'], broker_id(r)) for r in rows})
    out = []
    for r in rows:
        qty, price = _f(r['qty']), _f(r['price'])
        if not qty or not price or price <= 0:
            continue
        notional = abs(qty) * price
        owners = alloc.get(r['id']) or []
        named = sum(f for _, f in owners)
        if r['tag'] == 'probe' and not owners:
            owners = [('probe', 1.0)]
        elif r['venue'] == 'bybit' and not owners:
            owners = [(f"{r['tag'] or 'other'} (bybit)", 1.0)]
        elif named < 1 - 1e-6:
            owners = owners + [('unattributed', 1.0 - named)]
        reported = _f(r['fee_reported'])
        fee = reported if reported is not None else _f(r['fee']) or 0.0
        if reported is not None or (r['venue'] in ('kalshi', 'bybit') and r['fee'] is not None):
            basis = 'reported'
        else:  # a fee the venue did not report (the ledger's ``fee`` NULL): counted as 0 here, labelled omitted
            basis = 'omitted' if r['fee'] is None else 'estimated'
        impact, fee_model = _impact(recs.get((r['venue'], broker_id(r))), qty)
        sign = 1.0 if r['side'] == 'buy' else -1.0
        status, shortfall = 'no decision price', None
        ref = _decision(r['venue'], r['side'], r['effect'], _f(r['split_ref_price']))
        if ref is not None and r['venue'] == 'kalshi' and abs(price - ref) > KALSHI_MISMATCH:
            status = 'unit mismatch'
        elif ref is not None:
            status, shortfall = 'computed', sign * (price - ref) * abs(qty)
        out.append({'id': r['id'], 'venue': r['venue'], 'account': r['account'], 'symbol': r['symbol'], 'side': r['side'],
                    'at': r['at'], 'tag': r['tag'], 'qty': abs(qty), 'notional': notional, 'owners': owners,
                    'fee': fee, 'fee_basis': basis, 'fee_model': fee_model, 'impact': impact, 'shortfall': shortfall,
                    'shortfall_status': status,
                    'delay': shortfall - impact if shortfall is not None and impact is not None else None})
    return out, {'ledger': 'read', 'fill_record': 'read' if recs else 'missing or empty'}


class _Sum:
    def __init__(self):
        self.n, self.qty, self.notional, self.fee = 0, 0.0, 0.0, 0.0
        self.impact, self.impact_n = 0.0, 0.0
        self.shortfall, self.shortfall_n = 0.0, 0.0
        self.delay, self.delay_n = 0.0, 0.0
        self.fee_model, self.fee_model_n = 0.0, 0.0
        self.venues, self.first, self.last = set(), None, None

    def add(self, c: dict, frac: float) -> None:
        n = c['notional'] * frac
        self.n += 1
        self.qty += c['qty'] * frac
        self.notional += n
        self.fee += c['fee'] * frac
        for name in ('impact', 'shortfall', 'delay', 'fee_model'):
            if c[name] is not None:
                setattr(self, name, getattr(self, name) + c[name] * frac)
                setattr(self, name + '_n', getattr(self, name + '_n') + n)
        self.venues.add(c['venue'])
        self.first = min(self.first or c['at'], c['at'])
        self.last = max(self.last or c['at'], c['at'])

    def view(self) -> dict:
        cov = lambda covered: round(covered / self.notional, 3) if self.notional else None  # noqa: E731
        return {'fills': self.n, 'venues': sorted(self.venues), 'notional_usd': round(self.notional, 2),
                'fee_usd': round(self.fee, 2), 'fee_bp': _bp(self.fee, self.notional),
                'impact_bp': _bp(self.impact, self.impact_n), 'impact_coverage': cov(self.impact_n),
                'shortfall_bp': _bp(self.shortfall, self.shortfall_n), 'shortfall_coverage': cov(self.shortfall_n),
                'delay_bp': _bp(self.delay, self.delay_n), 'first': self.first, 'last': self.last}


def experiment(name: str, root: Path = EXPERIMENTS) -> dict | None:
    """The cost the experiment's backtest charges (``cost_bps``, ``stress_cost_bps``) and when it trades."""
    path = Path(root) / f'{name}.toml'
    if not path.exists():
        return None
    try:
        d = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return None
    try:
        from lab.strategies.library import EXECUTION
        execution = EXECUTION.get(d.get('strategy'))
    except Exception:  # noqa: BLE001 - the execution label is display only
        execution = None
    return {'base_bp': _f(d.get('cost_bps')), 'stress_bp': _f(d.get('stress_cost_bps')), 'execution': execution}


def _capitals(state_dir: Path | None) -> dict[str, float]:
    """Each sleeve's latest fill-NAV capital (``valuations.jsonl``)."""
    from lab.accounting import fill_nav
    try:
        records = fill_nav.read(Path(state_dir or os.environ.get('LAB_LIVE_DIR', ledger.ROOT / 'data' / 'live')))
    except Exception:  # noqa: BLE001 - no capital, no turnover
        return {}
    out = {}
    for r in records:
        cap = _f(r.get('capital'))
        if r.get('sleeve') and cap and cap > 0:
            out[r['sleeve']] = cap
    return out


def _days(first: str | None, now: datetime) -> float | None:
    try:
        t = datetime.fromisoformat(str(first).replace('Z', '+00:00'))
    except ValueError:
        return None
    t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return (now - t).total_seconds() / 86400


def judge(cost_bp, assumed_bp, fills: int, excess, turnover) -> tuple[str | None, dict | None]:
    """(verdict, edge) from a strategy's real and assumed cost per side, its edge over T-bills and its turnover."""
    if fills < MIN_FILLS or cost_bp is None:
        return 'too_few_fills', None
    edge = None
    if excess is not None and turnover is not None and assumed_bp is not None:
        edge = {'assumed': round(excess, 4), 'real': round(excess - (cost_bp - assumed_bp) / 1e4 * turnover, 4)}
    if excess is not None and excess <= 0:
        return 'no_edge', edge
    if edge is not None and edge['real'] <= 0:
        return 'edge_gone', edge
    if assumed_bp is not None and cost_bp > assumed_bp:
        return 'above_assumed', edge
    return ('within' if assumed_bp is not None else None), edge


def _strategy(name: str, s: _Sum, exp: dict | None, hurdle: dict, capital: float | None, now: datetime) -> dict:
    v = s.view()
    kalshi = v['venues'] == ['kalshi']
    at_decision = kalshi or (exp or {}).get('execution') == 'close'
    if at_decision and v['shortfall_bp'] is not None:
        extra, basis = v['shortfall_bp'], 'fee + slippage vs the decision price'
    elif v['impact_bp'] is not None:
        extra, basis = v['impact_bp'], 'fee + spread and impact vs the market mid at the fill'
    else:
        extra, basis = 0.0, 'fee only (no spread or decision price measured)'
    cost_bp = round((v['fee_bp'] or 0.0) + extra, 2) if v['fee_bp'] is not None else None
    if kalshi:
        assumed, base, src = _bp(s.fee_model, s.fee_model_n), None, 'scorecard fee model at the signal price'
    elif exp:
        assumed, base, src = exp['stress_bp'], exp['base_bp'], f'lab/experiments/{name}.toml stress_cost_bps'
    else:
        assumed, base, src = None, None, None
    days = _days(s.first, now)
    turnover = (round(s.notional / capital * 365 / days, 2) if capital and days and days >= MIN_DAYS else None)
    h = hurdle.get(name) if isinstance(hurdle.get(name), dict) else {}
    verdict, edge = judge(cost_bp, assumed, s.n, _f(h.get('holdout_excess_cash')), turnover)
    if verdict == 'within' and basis.startswith('fee only'):
        verdict = None  # the fee alone cannot show a cost within the backtest's: no spread or slippage was measured
    return {'strategy': name, **v, 'cost_bp': cost_bp, 'basis': basis, 'assumed_bp': assumed, 'base_bp': base,
            'assumed_source': src, 'gap_bp': round(cost_bp - assumed, 2) if None not in (cost_bp, assumed) else None,
            'turnover': turnover, 'capital_usd': capital, 'edge': edge, 'verdict': verdict,
            'verdict_text': VERDICT_TEXT.get(verdict), 'contracts': round(s.qty, 2) if kalshi else None,
            'extra_per_contract': (round((s.fee + (s.shortfall if v['shortfall_bp'] is not None else 0.0) - s.fee_model)
                                         / s.qty, 4) if kalshi and s.qty and s.fee_model_n >= s.notional - 1e-9 else None)}


def _group(c: dict) -> str:
    if c['venue'] == 'kalshi':
        return 'kalshi events'
    kind = 'crypto' if _crypto(c['venue'], c['symbol']) else 'stocks and ETFs'
    return f"{c['venue']} {kind}{' (probe)' if c['tag'] == 'probe' else ''}"


def build(ledger_path: Path | None = None, record_path: Path | None = None, state_dir: Path | None = None,
          experiments: Path = EXPERIMENTS, hurdle_path: Path = HURDLE, now: datetime | None = None) -> dict:
    """The cost ledger: per strategy (``strategies``), per venue and asset class (``venues``), and the latest fills."""
    now = now or datetime.now(timezone.utc)
    rows, sources = fill_costs(ledger_path, record_path)
    try:
        hurdle = json.loads(Path(hurdle_path).read_text()).get('experiments') or {}
    except (OSError, ValueError, AttributeError):
        hurdle = {}
    capitals = _capitals(state_dir)
    by, venues = defaultdict(_Sum), defaultdict(_Sum)
    for c in rows:
        for name, frac in c['owners']:
            if frac > 0:
                by[name].add(c, frac)
        venues[_group(c)].add(c, 1.0)
    strategies = sorted((_strategy(n, s, experiment(n, experiments), hurdle, capitals.get(n), now) for n, s in by.items()),
                        key=lambda r: -r['notional_usd'])
    recent = [{k: (round(c[k], 4) if isinstance(c[k], float) else c[k]) for k in
               ('id', 'venue', 'symbol', 'side', 'at', 'notional', 'fee', 'fee_basis', 'impact', 'shortfall', 'shortfall_status')}
              | {'owners': [o for o, _ in c['owners']]} for c in rows[-50:]][::-1]
    return {'as_of': now.isoformat().replace('+00:00', 'Z'), 'sources': sources, 'fills': len(rows),
            'strategies': strategies, 'venues': {k: v.view() for k, v in sorted(venues.items())},
            'flagged': [s['strategy'] for s in strategies if s['verdict'] in ('edge_gone', 'above_assumed')],
            'recent': recent, 'basis': 'lab/costs.py: fee, spread and impact vs the mainnet mid, slippage vs the decision '
            'price; per side, in bp of notional; positive is a cost'}


def attach(alphas: list | None, report: dict | None) -> list | None:
    """``alphas[]`` with each alpha's ``cost`` (its strategy row, cut to what the Desk shows). A Kalshi scanner's edge
    test is made here, from its scorecard's mean per contract (``forward.mean``, net of the modelled fee at the signal
    price) less what the desk paid on top per contract (``extra_per_contract``)."""
    if not isinstance(alphas, list) or not isinstance(report, dict):
        return alphas
    rows = {r['strategy']: r for r in report.get('strategies') or []}
    out = []
    for a in alphas:
        r = rows.get(a.get('id')) if isinstance(a, dict) else None
        if r is None:
            out.append(a)
            continue
        cost = {k: r.get(k) for k in ('cost_bp', 'assumed_bp', 'gap_bp', 'fee_bp', 'impact_bp', 'shortfall_bp', 'fills',
                                      'basis', 'edge', 'turnover', 'verdict', 'verdict_text')}
        mean = _f((a.get('forward') or {}).get('mean'))
        if r['venues'] == ['kalshi'] and r['verdict'] != 'too_few_fills' and mean is not None and r['extra_per_contract'] is not None:
            real = mean - r['extra_per_contract']
            cost['edge'] = {'assumed': round(mean, 4), 'real': round(real, 4), 'unit': 'usd_per_contract'}
            cost['verdict'] = 'no_edge' if mean <= 0 else 'edge_gone' if real <= 0 else cost['verdict']
            cost['verdict_text'] = VERDICT_TEXT.get(cost['verdict'])
        out.append({**a, 'cost': cost})
    return out

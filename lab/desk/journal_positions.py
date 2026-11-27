"""The Journal's closed positions and closed trades, with what each cost against what the research assumed.

The owner's ask (2026-11-11): split trades into closed positions and closed trades, and make more sense of costs.

* A closed position is one round trip: the FIFO lots one closing order closed (``pnl_calendar.by_closing_order``), with
  its holding period, prices, gross and net P&L, the sleeve that opened it and why it closed (``reason``).
* A closed trade is one fill (an order leg) with its own fee and slippage.
* Costs per position come from ``lab.accounting.costs.fill_costs`` (the cost ledger), cut to the share of each fill the position's
  lots used: the fee the venue reported, and the slippage against the decision price or the spread against the market
  mid at the fill, whichever the sleeve's backtest charges (``lab.accounting.costs._strategy``), in USD and in bp of the notional
  of both legs, so it is a cost per side. The model is the sleeve's ``stress_cost_bps`` (its experiment file), a
  Kalshi position's modelled fee, else 25 bp for Alpaca crypto (AGENTS.md "Costs are stressed"); a position whose
  sleeve has no modelled cost shows none and is left out of the comparison.

Why a position closed comes from its closing order's line in ``fill_splits.jsonl`` (``ledger.split_records``, joined by
the client order id ``pnl_calendar._fill_why`` reads from ``fill_meta.split_cid``): the ``exit`` evidence
``lab.trading.live._exit_capture`` copied as the order went out. In order: settled at expiry; a latched kill of the
sleeve that opened it; its stop; an AI idea exiting it (with the idea's own reason); a reduction sent while the
daily loss limit stood (``exit.fence.kind`` ``daily_loss``); the opening sleeve's ``exit.intent``: a signal exit (its
target for the symbol was zero) or a rebalance; a reconcile; a session order. A session order recorded before
``intent`` existed (2026-11-14) does not say which applied, so it reads "Session order (signal or rebalance)", never
"Signal exit"; old records are not rewritten. A perps position's reason is its closing fill's quote's ``reason``
(``lab.trading.perps.order_reason``, carried by ``pnl_calendar.match_perps`` as ``perps_reason``); a fill quoted before
it was recorded reads "Not recorded".

Read-only: it opens the ledger and the fill record read-only (through ``lab.accounting.costs``) and calls no broker. A
perps position carries the funding it paid or received (``funding``, positive = received, already in ``pnl``;
``pnl_calendar.add_funding``) when the venue's funding was read over its whole holding, else ``funding`` None and
``funding_basis`` saying why; the costs' "Not measured" names those positions.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from lab.accounting import costs
from lab.desk import sleeves as sleeve_list

CRYPTO_BP = 25.0              # Alpaca crypto per side (AGENTS.md "Costs are stressed"); used when no experiment states one
MAX_POSITIONS = 600           # newest positions sent for a month
MAX_TRADES = 600              # newest fills sent for a month
FULL = 0.999                  # a measure covering this much of the notional counts as measured
SESSION = ('session', 'Session order (signal or rebalance)')
REASONS = {
    'intraday_stop': ('stop', 'Stop hit'),
    'crypto_session': SESSION,
    'equity_session': SESSION,
    'reconcile': ('reconcile', 'Reconciled to the broker'),
}
UNRECORDED = ('unknown', 'Not recorded')
LOSS_LIMIT = ('loss_limit', 'Daily loss limit (reductions only)')
INTENTS = {'signal': ('signal', 'Signal exit'), 'rebalance': ('rebalance', 'Rebalance')}
PERPS_REASONS = {  # lab.trading.perps.ORDER_REASONS
    'hedge': ('hedge', 'Hedge follows the bets'),
    'mirror': ('mirror', 'Mirror rebalance'),
    'hedge_mirror': ('hedge_mirror', 'Hedge and mirror netted'),
    'unwind': ('unwind', 'Unwound: no bet or sleeve wants the coin'),
    'kill': ('kill', 'Sleeve kill (latched)'),
    'gross_cut': ('gross_cut', 'Cut to the gross cap'),
}
AI_SLEEVE = 'ai-ideas'        # lab.trading.live.AI_SLEEVE (not imported: the journal stays clear of the trading module)


def _f(v) -> float | None:
    return costs._f(v)


def _t(stamp) -> datetime | None:
    from lab.desk.pnl_calendar import _when
    return _when(stamp)


def reason(t: dict, rec: dict | None = None) -> tuple[str, str]:
    """(code, plain label) of why a position closed: its exit kind, the closing order's split record ``rec`` (its
    ``exit`` evidence, module doc) and the path that sent that order."""
    if t.get('exit') == 'settlement':
        return 'settled', 'Settled at expiry'
    if t.get('perps_reason') in PERPS_REASONS:
        return PERPS_REASONS[t['perps_reason']]
    ev = (rec or {}).get('exit')
    ev = ev if isinstance(ev, dict) else {}
    sleeve = t.get('sleeve')

    def names_sleeve(key: str) -> bool:
        return sleeve is not None and isinstance(ev.get(key), dict) and sleeve in ev[key]

    if names_sleeve('kill'):
        return 'kill', 'Sleeve kill (latched)'
    if t.get('exit_path') == 'intraday_stop' or names_sleeve('stop'):
        return REASONS['intraday_stop']
    ideas = [i for i in ev.get('ai_ideas') or [] if isinstance(i, dict)]
    if ideas and sleeve in (AI_SLEEVE, None):
        why = sorted({str(i['exit_reason']) for i in ideas if i.get('exit_reason')})
        return 'ai_exit', 'AI idea exit' + (f": {', '.join(why)}" if why else '')
    fence = ev.get('fence')
    if isinstance(fence, dict) and fence.get('kind') == 'daily_loss':
        return LOSS_LIMIT
    intent = ev.get('intent')
    if isinstance(intent, dict) and sleeve is not None and intent.get(sleeve) in INTENTS:
        return INTENTS[intent[sleeve]]
    return REASONS.get(t.get('exit_path'), UNRECORDED)


def split_index(path=None) -> tuple[dict, dict]:
    """``({cid: record}, source)``: the split records by client order id (a record with exit evidence wins over a bare
    duplicate) and the Journal's source row for them. A missing or unreadable file is named; the reasons then come from
    the ledger's path alone."""
    from lab.accounting import fill_nav, ledger
    p = path if path is not None else ledger.DB.parent / fill_nav.SPLITS
    name = 'fill splits'
    try:
        if not p.exists():
            return {}, {'name': name, 'status': 'unavailable',
                        'reason': f'{p.name} not found: kill, stop and AI-exit reasons not read'}
        out: dict = {}
        for r in ledger.split_records(p):
            cid = r.get('cid')
            if cid and (cid not in out or (r.get('exit') and not out[cid].get('exit'))):
                out[cid] = r
    except Exception as e:  # noqa: BLE001 - the journal still shows positions, reasons from the ledger path only
        return {}, {'name': name, 'status': 'failed', 'reason': f'{type(e).__name__}: {str(e)[:120]}'}
    return out, {'name': name, 'status': 'ok', 'records': len(out)}


def hold_hours(t: dict) -> float | None:
    a, b = _t(t.get('opened_at')), _t(t.get('closed_at'))
    return round((b - a).total_seconds() / 3600, 2) if a and b and b >= a else None


def _model_bp(sleeve: str | None, tag: str | None, venue: str, symbol: str, cache: dict, root) -> float | None:
    for name in (sleeve, tag):
        if not name:
            continue
        if name not in cache:
            cache[name] = costs.experiment(name, root)
        exp = cache[name]
        if exp and exp.get('stress_bp') is not None:
            return exp['stress_bp']
    if venue == 'alpaca' and costs._crypto(venue, symbol):
        return CRYPTO_BP
    return None


def _at_decision(sleeve: str | None, tag: str | None, venue: str, cache: dict) -> bool:
    if venue == 'kalshi':
        return True
    for name in (sleeve, tag):
        exp = cache.get(name) if name else None
        if exp and exp.get('execution') == 'close':
            return True
    return False


def position(t: dict, by_fill: dict, cache: dict, root=costs.EXPERIMENTS, splits: dict | None = None) -> dict:
    """One closed position for the Journal, costs attached; ``splits`` the split records by client id (``split_index``)."""
    code, label = reason(t, (splits or {}).get(t.get('exit_cid')))
    sleeve, tag, venue = t.get('sleeve'), t.get('tag'), t.get('venue') or ''
    model_bp = _model_bp(sleeve, tag, venue, t.get('symbol') or '', cache, root)
    decision = _at_decision(sleeve, tag, venue, cache)
    notional = covered = slip = fee_model = model_n = 0.0
    for leg in t.get('legs') or []:
        c = by_fill.get(leg.get('id'))
        qty = _f(leg.get('qty'))
        if not c or not qty or not c['qty']:
            continue
        share = min(1.0, qty / c['qty'])
        n = c['notional'] * share
        notional += n
        extra = c['shortfall'] if decision else c['impact']
        if extra is not None:
            slip += extra * share
            covered += n
        if c['fee_model'] is not None:
            fee_model += c['fee_model'] * share
            model_n += n
    fees = _f(t.get('fees')) or 0.0
    state = 'fee_only' if not covered else 'measured' if covered >= notional * FULL else 'partial'
    cost_usd = fees + (slip if covered else 0.0)
    cost_bp = round(cost_usd / notional * 1e4, 2) if notional else None
    if venue == 'kalshi' and model_n >= notional * FULL and notional:
        model_bp = round(fee_model / notional * 1e4, 2)
    model_usd = model_bp * notional / 1e4 if model_bp is not None and notional else None
    return {'account': t.get('account'), 'account_label': t.get('account_label'), 'venue': venue, 'symbol': t.get('symbol'),
            'direction': t.get('direction'), 'sleeve': sleeve, 'attribution': t.get('attribution'), 'tag': tag,
            'entry_order': t.get('entry_order'), 'exit_order': t.get('exit_order'), 'qty': t.get('qty'),
            'entry_price': t.get('entry_price'), 'exit_price': t.get('exit_price'), 'opened_at': t.get('opened_at'),
            'closed_at': t.get('closed_at'), 'hold_hours': hold_hours(t), 'gross': t.get('gross'), 'fees': fees,
            'pnl': t.get('pnl'), 'reason': code, 'reason_label': label,
            **({'funding': round(t['funding'], 4) if t.get('funding') is not None else None,
                'funding_basis': t.get('funding_basis')} if 'funding_basis' in t else {}),
            'notional': round(notional, 2) if notional else None, 'slippage': round(slip, 4) if covered else None,
            'cost': round(cost_usd, 4), 'cost_bp': cost_bp, 'model_bp': model_bp,
            'model_cost': round(model_usd, 4) if model_usd is not None else None,
            'basis': state,
            'legs': [leg.get('id') for leg in t.get('legs') or []]}


def _group_of(p: dict) -> str:
    if p['venue'] == 'kalshi':
        return 'Kalshi event contracts'
    if p['venue'] in ('okx', 'bybit'):
        return f"{p['account_label'] or p['venue']} perps"
    kind = 'crypto' if costs._crypto(p['venue'], p['symbol'] or '') else 'stocks and ETFs'
    return f"{p['account_label'] or p['venue']} {kind}"


def _rollup(label: str, rows: list[dict]) -> dict:
    n = sum(p['notional'] or 0.0 for p in rows)
    fees = sum(p['fees'] for p in rows)
    slip = sum(p['slippage'] or 0.0 for p in rows)
    cost = sum(p['cost'] for p in rows)
    both = [p for p in rows if p['model_cost'] is not None and p['notional']]
    m_n, m_cost = sum(p['notional'] for p in both), sum(p['model_cost'] for p in both)
    real_bp = round(sum(p['cost'] for p in both) / m_n * 1e4, 2) if m_n else None  # like for like: positions with a model
    model_bp = round(m_cost / m_n * 1e4, 2) if m_n else None
    gap = round(real_bp - model_bp, 2) if None not in (real_bp, model_bp) else None
    return {'label': label, 'positions': len(rows), 'notional': round(n, 2), 'fees': round(fees, 2), 'slippage': round(slip, 2),
            'cost': round(cost, 2), 'cost_bp': round(cost / n * 1e4, 2) if n else None, 'model_bp': model_bp,
            'compared_bp': real_bp, 'compared': len(both), 'gap_bp': gap, 'model_cost': round(m_cost, 2) if m_n else None,
            'unmeasured': sum(p['basis'] != 'measured' for p in rows), 'verdict': verdict(gap, len(both))}


def verdict(gap, n: int) -> str | None:
    """Plain words for live cost against the modelled one (per side, bp). Within 1 bp is 'about the model'."""
    if gap is None:
        return None
    if n < costs.MIN_FILLS:
        return 'too_few'
    return 'above' if gap > 1 else 'below' if gap < -1 else 'about'


def summary(positions: list[dict], listing: dict | None = None) -> dict:
    """The month's costs: one total, then per venue class and per sleeve (the compared figures use only positions with a model).
    Each sleeve row carries its ``state`` and ``kind`` from ``listing`` (``lab.desk.sleeves``; ``unavailable`` without one)."""
    groups, sleeves = defaultdict(list), defaultdict(list)
    for p in positions:
        groups[_group_of(p)].append(p)
        sleeves[p['sleeve'] or p.get('attribution') or 'unattributed'].append(p)  # a label, never a tag as a strategy (#3007)
    unread = [p for p in positions if p['venue'] in ('okx', 'bybit') and p.get('funding') is None]
    whys = sorted({str(p.get('funding_basis') or 'funding not read') for p in unread})
    return {'total': _rollup('All positions', positions),
            'groups': sorted((_rollup(k, v) for k, v in groups.items()), key=lambda r: -r['notional']),
            'sleeves': sleeve_list.with_states(sorted((_rollup(k, v) for k, v in sleeves.items()), key=lambda r: -r['notional']),
                                               'label', listing),
            'not_measured': ([f"Perps funding for {len(unread)} position{'s' if len(unread) != 1 else ''}: "
                              f"{'; '.join(whys)}. Their net is price less trading fees only."] if unread else []),
            'basis': 'Per side, in bp of the notional of both legs. Live = fee plus slippage against the decision price '
                     '(sleeves the backtest trades at the close and Kalshi) or spread against the market mid at the fill. '
                     'Model = the sleeve\'s stress_cost_bps, a Kalshi position\'s modelled fee, else 25 bp for Alpaca crypto.'}


def trade_rows(fills: list[dict], by_fill: dict, roles: dict) -> list[dict]:
    """The month's fills as closed trades: side, size, price, fee, slippage against the decision price or the mid, and
    whether the fill opened or closed one of the month's positions (``roles``: fill id to 'entry' or 'exit'). ``sleeve``
    and ``attribution`` are the fill's own (``pnl_calendar.records``: ``ledger.fill_sleeve``, as on Trades)."""
    out = []
    for f in fills:
        c = by_fill.get(f.get('id')) or {}
        out.append({'id': f.get('id'), 'order_id': f.get('order_id'), 'account_label': f.get('account_label'),
                    'venue': f.get('venue'), 'symbol': f.get('symbol'),
                    'side': f.get('side'), 'qty': f.get('qty'), 'price': f.get('price'), 'at': f.get('at'), 'tag': f.get('tag'),
                    'fee': _f(f.get('fee')), 'notional': c.get('notional'), 'impact': c.get('impact'),
                    'shortfall': c.get('shortfall'), 'role': roles.get(f.get('id')),
                    'sleeve': f.get('sleeve'), 'attribution': f.get('attribution')})
    return out


def build(trades: list[dict], fills: list[dict], root=costs.EXPERIMENTS, ledger_path=None, record_path=None,
          splits_path=None) -> dict:
    """``{positions, positions_total, trades, trades_total, costs, sources}`` for the month's closed ``trades`` and ``fills``
    (``pnl_calendar.records()`` rows already cut to the month). A cost ledger that cannot be read leaves the positions
    with their fees alone and names the reason."""
    try:
        rows, src = costs.fill_costs(ledger_path, record_path)
    except Exception as e:  # noqa: BLE001 - the journal still shows positions, fees only
        rows, src = [], {'cost_ledger': f'{type(e).__name__}: {str(e)[:120]}'}
    by_fill = {c['id']: c for c in rows}
    cache: dict = {}
    for t in trades:  # warm the experiment cache so ``_at_decision`` sees each sleeve's execution timing
        for name in (t.get('sleeve'), t.get('tag')):
            if name and name not in cache:
                cache[name] = costs.experiment(name, root)
    splits, split_src = split_index(splits_path)
    positions = [position(t, by_fill, cache, root, splits) for t in trades]
    positions.sort(key=lambda p: str(p['closed_at'] or ''), reverse=True)
    roles = {}
    for t in trades:
        legs = t.get('legs') or []
        for leg in legs:
            roles[leg['id']] = leg.get('role')
    fills = sorted(fills, key=lambda f: str(f.get('at') or ''), reverse=True)
    status = 'ok' if src.get('ledger') == 'read' else 'unavailable'
    return {'positions': positions[:MAX_POSITIONS], 'positions_total': len(positions), 'trades': trade_rows(fills[:MAX_TRADES], by_fill, roles),
            'trades_total': len(fills), 'costs': summary(positions, sleeve_list.cached()),
            'sources': [{'name': 'cost ledger', 'status': status, **({'reason': str(src)} if status != 'ok' else {})},
                        split_src]}

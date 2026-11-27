"""preview, plan_sleeves, plan_limits, WHY_MAX and more: moved out of lab/trading/live.py (the
split plan, #2491). lab/trading/live.py binds every name here back."""
from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from lab.research import registry
from lab.trading import options_fence
from typing import Any
import copy
import json
import logging
import math
import numpy as np
import os
import pandas as pd

log = logging.getLogger('lab.trading.live')


def preview(now: datetime | None = None) -> dict:
    """What the trader will do at the next open session, without placing orders."""
    api = live.Alpaca()
    if not api.configured:
        return {'status': 'not_configured'}
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(live.NY)
    cal = api.get(f'/v2/calendar?start={(local.date() - timedelta(days=10)).isoformat()}'
                  f'&end={(local.date() + timedelta(days=10)).isoformat()}')
    for i, row in enumerate(cal):
        hh, mm = map(int, row['open'].split(':'))
        opens = datetime.fromisoformat(row['date']).replace(hour=hh, minute=mm, tzinfo=live.NY)
        if opens - timedelta(minutes=live.SESSIONS['open'][2]) > local and i > 0:
            break
    else:
        return {'status': 'no_upcoming_session'}
    journal = json.loads(json.dumps(live._journal()))  # never mutate the saved journal
    before = copy.deepcopy(journal.get('sleeves'))  # the targets before this plan: a re-weight's why (#3065)
    fence = live.restore_fence()  # the plan shows what the trader would send: entries withheld while fenced (#373)
    report = live._plan(api, journal, 'open', row['date'], pd.Timestamp(cal[i - 1]['date']), now,
                   f"preview-{row['date']}-open", execute=False, fence=fence)
    annotate_orders(report['orders'], journal, report['sleeves'], 'shares', before=before or {})
    report['sleeves'] = plan_sleeves(report['sleeves'])
    trades_at = opens - timedelta(minutes=live.SESSIONS['open'][1])  # when the orders go out (10:00 ET), not the bell
    out = {**report, 'status': 'preview', 'session_at': trades_at.isoformat(), 'market_open': opens.isoformat(),
           'computed_at': now.isoformat(), 'limits': plan_limits(report.get('allocation'))}
    if any(live.is_crypto(e) for e in live.passing()):
        utc = now.astimezone(timezone.utc)
        done = any(r['id'] == f'{utc.date().isoformat()}-crypto' and r.get('executed') for r in live._journal()['runs'])
        next_crypto = (datetime.combine(utc.date() + timedelta(days=1), live.CRYPTO_START, timezone.utc) if done else
                       max(utc, datetime.combine(utc.date(), live.CRYPTO_START, timezone.utc)))
        crypto_journal = json.loads(json.dumps(live._journal()))
        prior = copy.deepcopy(crypto_journal.get('sleeves'))  # the targets before this plan: unowned remainders (#795)
        capi = live.crypto_api(api)
        waiting = baseline_wait(capi) if capi.configured else None
        crypto: dict[str, Any] = (
            {'status': 'not_configured', 'detail': live.crypto_api_detail(), 'sleeves': {}, 'orders': []} if not capi.configured else
            {'status': 'waiting_baseline', 'sleeves': {}, 'orders': []} if waiting else
            live._plan_crypto(capi, crypto_journal, next_crypto, f'preview-{next_crypto.date()}-crypto', False, quotes_at=utc, fence=fence))
        c_orders: list[dict] = [o for o in (crypto.get('orders') or []) if isinstance(o, dict)]
        c_sleeves: dict = dict(crypto['sleeves']) if isinstance(crypto.get('sleeves'), dict) else {}
        annotate_orders(c_orders, crypto_journal, c_sleeves, 'usd', prior=prior or {})
        out['crypto'] = {k: crypto.get(k) for k in ('sleeves', 'orders')} | {'session_at': next_crypto.isoformat(),
                                                                              'sleeves': plan_sleeves(c_sleeves)}
        if crypto.get('restore_fence'):
            out['crypto']['restore_fence'] = crypto['restore_fence']
        if waiting:  # #3044: no crypto plan until the baseline exists; the Desk reads ``error`` as "plan unavailable"
            out['crypto'] |= {'status': 'waiting_baseline', 'error': waiting}
        elif crypto.get('status') == 'not_configured':  # #3058: no keys is no plan, never "nothing to send"
            out['crypto'] |= {'status': 'not_configured', 'error': f"crypto venue not configured: {crypto['detail']}"}
        for k in ('venue', 'held_buys', 'stale_quotes', 'stale_sells', 'seed_sales_skipped'):  # #856: a held buy is served, not dropped
            if crypto.get(k):
                out['crypto'][k] = crypto[k]
    try:
        from lab.scanners.tokenized import gap_signals
        sig = gap_signals(now=now)
        tok_rep = report.get('tokenized_gap')
        out['tokenized_gap'] = {
            **(tok_rep if isinstance(tok_rep, dict) else {}),
            'signals': sig,
            'candidates': sig.get('execution_candidates', []),
        }
    except Exception as e:
        log.warning("tokenized_gap preview error: %s", e)
        out['tokenized_gap'] = {'candidates': [], 'error': str(e)}
    return out


def baseline_wait(capi) -> str | None:
    """Why the preview has no crypto plan, or None: a seeded crypto venue (``live.SEEDED_CRYPTO_VENUES``) with no
    registered baseline (#3044). Its equity is undefined until then (``CcxtVenue.equity`` raises), and only the executed
    crypto session registers it (``live._venue_baseline``, when the desk is flat there): a preview never writes one. A
    corrupt baseline still raises here, a failed read."""
    venue = getattr(capi, 'venue', None)
    if venue is None or not getattr(venue, 'seeded', False) or venue.baseline() is not None:
        return None
    return (f'waiting for the {live.CRYPTO_VENUE} baseline: the next crypto session registers it when the desk is flat '
            f'on {live.CRYPTO_VENUE}, then sizes the crypto sleeves on that equity; no crypto plan until then')


def plan_sleeves(sleeves: dict | None) -> dict:
    """A preview's sleeves without ``nav`` and ``drawdown``. The preview marks the held sleeves to the latest closes,
    today's unfinished bar included (2026-09-26: crypto-trend 1.0004, crypto-trend-basket 1.0053), so its NAV is a
    projection, not the forward record. The payload has one sleeve NAV: the journal's, recorded at each executed
    session (``accounts.sleeves.*.nav``, ``sleeve_history``), which the kill rule and the alpha records use."""
    return {name: ({k: v for k, v in s.items() if k not in ('nav', 'drawdown')} if isinstance(s, dict) else s)
            for name, s in (sleeves or {}).items()}


def plan_limits(allocation: dict | None = None) -> dict:
    """The allocation limits the plan is sized by (``plan.value.limits``): the incubation tier's fixed share and
    kill drawdown, the cap on one promoted sleeve's share of the promoted budget, and the user's per-sleeve caps
    (share of equity, reason, date, where the freed weight goes, kill), and the user's sleeve kills and pauses. With the plan's ``allocation``
    (``allocation_view``) it also serves ``cash_share``: the equity the user caps leave uninvested, and why."""
    out = {'incubation': {'allocation': registry.INCUBATION['allocation'], 'kill_drawdown': registry.INCUBATION['kill_drawdown']},
           'max_sleeve_share': live.MAX_SLEEVE_SHARE,
           'allocation_caps': {k: {**v, 'freed_to': list(v.get('freed_to', ()))} for k, v in live.ALLOCATION_CAPS.items()},
           'sleeve_kills': {k: dict(v) for k, v in live.SLEEVE_KILLS.items()},
           'sleeve_pauses': {k: dict(v) for k, v in live.SLEEVE_PAUSES.items()}}
    if isinstance(allocation, dict):
        out['cash_share'] = {'share': round(float(allocation.get('cap_cash') or 0.0), 6), 'reason': allocation.get('cash_reason')}
    return out


WHY_MAX = 100  # characters in a planned order's ``why``


CADENCE = {5: 'weekly', 7: 'weekly', 21: 'monthly'}  # rebalance rows -> word (7: crypto's calendar days)


def _pending_text(ex: dict | None) -> str | None:
    """A crossed band that waits for the sleeve's rebalance row (``explain``'s ``pending``), e.g. ``below exit band, exits
    at monthly rebalance ~2026-10-14`` for an SMA sleeve, or ``turned negative, exits at 14-bar rebalance ~2026-10-05``
    for a momentum sleeve (it follows ``_signal_text``'s ``112d momentum -8%``). A coin the sizing cannot weight
    (``unsized``) reads ``unsized (vol unavailable), exits at ...``: its signal is still in. The date is an estimate. None
    when nothing is pending."""
    ex = ex or {}
    if ex.get('pending') not in ('exit', 'entry'):
        return None
    exit_ = ex['pending'] == 'exit'
    k = ex.get('rebalance')
    cadence = CADENCE.get(k, f'{k}-bar') if k else 'next'
    when = f" ~{ex['next_rebalance']}" if ex.get('next_rebalance') else ''
    if ex.get('unsized'):  # the signal is in; the exit comes from the sizing (#243 review)
        crossed = f"unsized ({ex['unsized']})"
    elif ex.get('distance_pct') is None and ex.get('momentum') is not None:  # momentum sleeve: its band is on momentum
        crossed = 'turned negative' if exit_ else 'turned positive'
    else:
        crossed = 'below exit band' if exit_ else 'above entry band'
    return f"{crossed}, {'exits' if exit_ else 'enters'} at {cadence} rebalance{when}"


def _signal_text(ex: dict | None) -> str | None:
    """The signal behind a sleeve's target for one symbol, from ``explain``: SMA distance or momentum."""
    ex = ex or {}
    if ex.get('distance_pct') is not None:
        d, w = ex['distance_pct'], ex.get('sma_window')
        return f"{d:+.1%} {'above' if d >= 0 else 'below'} {f'{w}d ' if w else ''}SMA"
    if ex.get('momentum') is not None:
        return f"{str(ex['lookback']) + 'd ' if ex.get('lookback') else ''}momentum {ex['momentum']:+.0%}"
    return None


def _weight_text(w: float) -> str:
    """A sleeve weight as the rule states it: ``1/6`` for an equal weight, else a percentage (``-12.5%``)."""
    n = round(1 / abs(w))
    return f"{'-' if w < 0 else ''}1/{n}" if n and abs(abs(w) * n - 1) < 1e-6 else f'{w:.1%}'


def _reweight_text(name: str, sym: str, target: float, plan: dict, before: dict | None) -> str | None:
    """``back to 1/6 weight (55 → 57)`` when the sleeve keeps ``sym``'s weight and only its share target moved (#3065):
    the rule holds a constant fraction of sleeve capital between rebalance rows, so a fall in the name's close (or a
    rise in capital) past ``MIN_TRADE_FRACTION`` tops it back up, and a rise trims it. ``before`` is the sleeves as saved
    before this plan; every number is read from it and from the plan, nothing is recomputed. None otherwise."""
    was = (before or {}).get(name)
    was = was if isinstance(was, dict) else {}
    held, w_was = (was.get('shares') or {}).get(sym), (was.get('weights') or {}).get(sym)
    w = (plan.get('weights') or {}).get(sym)
    if not (held and target and held != target and w and w_was is not None and abs(w - w_was) < 1e-9):
        return None
    return f'back to {_weight_text(w)} weight ({held:g} → {target:g})'


def _sleeve_why(name: str, sym: str, target: float, journal: dict, plan: dict | None, before: dict | None = None) -> str:
    """One sleeve's reason for its target in ``sym`` (``target`` 0: the sleeve wants none of it). ``before`` (the sleeves
    before the plan) lets a re-weight lead with why the order exists, then the signal state (#3065)."""
    if name == live.AI_SLEEVE:
        ideas = [i for i in (journal.get('ai_ideas') or {}).get('ideas', {}).values()
                 if i.get('symbol') == sym and i.get('status') in ('pending', 'open')]
        if ideas:
            i = ideas[0]
            return f"{name}: {i['side']} idea, stop {i['stop_pct']:g}%: {i.get('thesis') or ''}".rstrip(': ')
        return f'{name}: no open idea'
    if name == live.TREASURY:  # not a strategy: it parks the cash the sleeves leave idle, in steps the order ceiling allows
        goal = (journal['sleeves'].get(live.TREASURY) or {}).get('goal')
        return f"{name}: idle cash into T-bills{f', {target:g} of {goal} shares' if goal and goal != target else ''}"
    if name == live.TOKENIZED_GAP_SLEEVE:
        return f"{name}: 24/7 tokenized overnight gap lead at NYSE open"
    if name == live.RATINGS_SLEEVE:  # the desk's own rating, a model view (ADR 0038)
        r = ((journal['sleeves'].get(live.RATINGS_SLEEVE) or {}).get('ratings') or {}).get(sym)
        if r and target:
            return f"{name}: Overweight, conviction {float(r['conviction']):g}, 12-month target {float(r['target_pct']):+g}% (model view)"
        return f'{name}: not among its top {live.RATINGS_TOP_N} Overweights'
    if plan is None:
        return f'{name}: keeps its last target'  # not re-planned in this session (e.g. a close-session sleeve)
    if plan.get('skipped'):
        return f"{name}: {str(plan['skipped']).replace('_', ' ')}, last target kept"
    if sym in (plan.get('stopped') or []) or ((journal.get('exits') or {}).get(name, {}).get(sym) or {}).get('blocked'):
        return f'{name}: stopped out, waits for a fresh signal'
    ex = (plan.get('explain') or {}).get(sym)
    signal, pending = _signal_text(ex), _pending_text(ex)
    reweight = _reweight_text(name, sym, target, plan, before)
    if reweight:  # the order tops up or trims a held weight: say so first, then the signal it is held against
        return f'{name}: {reweight}' + (f', {pending or signal}' if pending or signal else '')
    if pending:  # a crossed band waiting for the rebalance row (#210): held until then, or not yet bought
        return f'{name}: {signal + ", " if signal else ""}{pending}'
    if not target:
        if isinstance(ex, dict) and ex.get('unsized'):  # the signal is in, but the sizing gives it no weight
            return f"{name}: {signal + ', ' if signal else ''}unsized ({ex['unsized']})"
        return f"{name}: out{f' ({signal})' if signal else ''}"
    text = f'{name}: {signal}' if signal else f"{name}: weight {(plan.get('weights') or {}).get(sym, 0):+.0%}"
    return text + (' (short skipped)' if sym in (plan.get('shorts_skipped') or {}) else '')


def annotate_orders(orders: list[dict], journal: dict, plans: dict, unit: str, prior: dict | None = None,
                    before: dict | None = None) -> None:
    """Give each planned order its owning sleeves (``sleeves``: name, target in ``unit`` and weight) and a
    short ``why`` (at most WHY_MAX characters): owners first, then sleeves that trade the symbol but want
    none of it now. ``journal`` is the plan's own copy (sleeve targets after planning).

    #795: an order whose symbol's newest submission on the same side raised carries ``last_submit_error``
    (``last_submit_error``, from the journal's runs; ``status`` rejected or unknown). With ``prior`` (the sleeves as
    saved, before this plan), an order in a symbol that no sleeve held before the plan and none holds after it is an
    unowned remainder, e.g. a coin whose exit failed after its sleeve had dropped it. Its ``why`` says so, never a
    sleeve's entry text: ``unowned remainder: no sleeve holds PEPE/USD``, then ``; last exit rejected (<error>)`` for a
    broker refusal or ``; last exit outcome unknown, may exist (<error>)`` when no refusal came back (the order may exist).

    #3065: with ``before`` (the sleeves before this plan, as ``prior`` but without the remainder rule), an order that
    only returns a held name to its unchanged weight says so (``_reweight_text``) instead of reading as a signal."""
    key = 'shares' if unit == 'shares' else 'notional'
    for o in orders:
        sym = o['symbol']
        owners = [{'name': name, 'target': sl[key][sym], 'unit': unit, 'weight': (sl.get('weights') or {}).get(sym)}
                  for name, sl in journal.get('sleeves', {}).items() if (sl.get(key) or {}).get(sym)]
        parts = [_sleeve_why(s['name'], sym, s['target'], journal, plans.get(s['name']), before) for s in owners]
        parts += [_sleeve_why(name, sym, 0, journal, plan) for name, plan in plans.items()
                  if isinstance(plan, dict) and name not in {s['name'] for s in owners} and sym in (plan.get('explain') or {})]
        why = '; '.join(parts) or 'no sleeve wants it: closes a position no live strategy owns'
        last = live.last_submit_error(journal.get('runs'), sym, o.get('side'))
        if last:
            o['last_submit_error'] = last
        if prior is not None and not owners and not _held_before(prior, key, sym):
            why = f'unowned remainder: no sleeve holds {sym}' + (
                '' if not last else f"; last exit rejected ({last['error']})" if last['status'] == 'rejected'
                else f"; last exit outcome unknown, may exist ({last['error']})")
        o['sleeves'] = owners
        o['why'] = why if len(why) <= WHY_MAX else why[:WHY_MAX - 1].rstrip(' ;:,') + '…'


def _held_before(prior: dict, key: str, sym: str) -> bool:
    """Whether any sleeve in ``prior`` (sleeves as saved, before a plan) held a non-zero ``key`` target in ``sym``."""
    return any(isinstance(sl, dict) and isinstance(sl.get(key), dict) and bool(sl[key].get(sym))
               for sl in (prior.values() if isinstance(prior, dict) else []))


def _cadence(exp: registry.Experiment, prices: dict, target: pd.DataFrame, state: pd.Series,
             unsized: str | None = None) -> dict:
    """``explain``'s rebalance fields for a symbol set: ``signal`` (the daily band state, 'in'/'out': price against its SMA
    band, or momentum against its band for ``crypto_trend``) always; with a ``rebalance`` of more than one row also the
    cadence, ``pending`` ('exit': the daily target is zero but the target is still held until the next rebalance row;
    'entry': the reverse; else None), ``bars_to_rebalance`` and ``next_rebalance`` (an estimated date: business days from
    the last bar, calendar days for crypto). Targets change only on every ``rebalance``-th row of the panel
    (``strategies._every``), so a band crossed between those rows acts at the next one. ``pending`` compares targets,
    which also pass through the strategy's sizing; with ``unsized`` (the reason, e.g. 'vol unavailable') a symbol whose
    signal is in but whose daily target is zero gets ``unsized``, so an exit or a missing weight that the signal does not
    explain says why. Display only: it reads ``strategy_targets`` and changes nothing."""
    k = int(exp.fixed.get('rebalance', 1) or 1)
    out: dict[str, dict[str, Any]] = {s: {'signal': 'in' if state.get(s, 0) > 0 else 'out'} for s in state.index}
    held = target.iloc[-1]
    # What the next rebalance row would set, prices unchanged (the held row itself for a daily sleeve).
    daily = held if k <= 1 else live.strategy_targets(exp, prices, rebalance=1).iloc[-1]
    if unsized:
        for s, row in out.items():
            if row['signal'] == 'in' and not abs(daily.get(s, 0)) > 1e-9:
                row['unsized'] = unsized
    if k <= 1:
        return out
    phase = (len(target) - 1) % k  # _every's phase: rows 0, k, 2k ... of the panel change targets
    bars = k - phase
    step = pd.Timedelta(days=bars) if live.is_crypto(exp) else pd.offsets.BDay(bars)
    when = str((target.index[-1] + step).date())
    for s, row in out.items():
        on, now = abs(daily.get(s, 0)) > 1e-9, abs(held.get(s, 0)) > 1e-9
        row.update(rebalance=k, pending='exit' if now and not on else 'entry' if on and not now else None,
                   bars_to_rebalance=bars, next_rebalance=when)
    return out


def _explain_fields(exp: registry.Experiment, prices: dict) -> dict:
    """``explain`` for a session report. Display only: it runs after the sleeve's targets are journalled, so a failure
    becomes ``explain: None`` with ``explain_error`` and a log line, and the run's orders still go out."""
    try:
        return {'explain': live.explain(exp, prices)}
    except Exception as e:
        log.exception('explain: %s failed; its targets and orders are unaffected', exp.name)
        return {'explain': None, 'explain_error': f'{type(e).__name__}: {e}'[:160]}


def _served_price(x) -> float | None:
    """A price level as ``explain`` serves it: 6 significant figures, never fewer than the 4 decimals served before
    (critique round 4, rank 21: ``round(x, 4)`` served PEPE's 3.77e-06 close as 0.0). Display only: nothing the trader
    decides with is rounded. A price of 10 or more is served as before; None, zero and non-finite values pass through."""
    if x is None:
        return None
    x = float(x)
    if x == 0 or not math.isfinite(x):
        return x
    return round(x, max(4, 5 - math.floor(math.log10(abs(x)))))


def explain(exp: registry.Experiment, prices: dict) -> dict:
    """Per-symbol inputs behind the latest target, for the terminal. The rebalance fields read ``strategy_targets``, the
    frame ``sleeve_targets`` takes its last row from, so ``pending`` agrees with the planned weights. Price levels are
    served at ``_served_price``'s precision; ``momentum`` and ``distance_pct`` are fractions at 4 decimals."""
    close = prices['close'][exp.universe]
    last = close.ffill().iloc[-1]
    out: dict[str, dict[str, Any]] = {s: {'close': live._served_price(last[s])} for s in exp.universe if pd.notna(last[s])}
    if exp.strategy in ('crypto_trend', 'tsmom_ls'):
        lookback, skip = exp.fixed.get('lookback', 28), exp.fixed.get('skip', 0)
        moms = close.shift(skip) / close.shift(lookback) - 1
        past = moms.iloc[-1]
        for s in out:
            if pd.notna(past[s]):
                out[s].update(momentum=round(float(past[s]), 4), lookback=lookback)
                if exp.strategy == 'tsmom_ls':  # both directions: the sign of momentum picks the side
                    out[s]['side'] = 'long' if past[s] > 0 else 'short' if past[s] < 0 else 'flat'
        if exp.strategy == 'crypto_trend':  # long-only momentum held between rebalance rows (#243, as #210 for sma_trend)
            band = exp.fixed.get('band', 0.0)
            state = _band_state(moms, band, -band)  # crypto_trend's signal: momentum above +band in, below -band out
            target = live.strategy_targets(exp, prices)  # the frame sleeve_targets reads its last row from
            # Short of a weight below 1e-9, a coin that is in gets no weight only when the sizing has no usable vol: its
            # own 30-day vol NaN (a missing bar) or infinite, any coin's vol zero (the infinite inverse vol turns every
            # share NaN, filled to 0), or the book's realized vol NaN or infinite (its scale is then 0).
            for s, fields in live._cadence(exp, prices, target, state[[s for s in out if pd.notna(past[s])]],
                                      unsized='vol unavailable').items():
                out[s].update(fields)
    if exp.strategy in ('sma_trend', 'crypto_trend_basket'):
        window, band = exp.fixed.get('window', 200), exp.fixed.get('band', 0.0)
        smas = close.rolling(window).mean()
        sma = smas.iloc[-1]
        for s in out:
            if pd.notna(sma[s]):
                out[s].update({'sma': live._served_price(sma[s]), 'sma_window': window, 'distance_pct': round(float(last[s] / sma[s] - 1), 4),
                               'enter_above': live._served_price(sma[s] * (1 + band)),
                               'exit_below': live._served_price(sma[s] * (1 - band))})
        state = _band_state(close, smas * (1 + band), smas * (1 - band))
        target = live.strategy_targets(exp, prices)  # the frame sleeve_targets reads its last row from
        for s, fields in live._cadence(exp, prices, target, state[[s for s in out if pd.notna(sma[s])]]).items():
            out[s].update(fields)
    return out


def _band_state(value: pd.DataFrame, upper, lower) -> pd.Series:
    """The daily hysteresis state on the last row, exactly as the strategies compute it: 1.0 after ``value`` last crossed
    above ``upper``, 0.0 after it last crossed below ``lower`` (ffill), out (0.0) before any crossing."""
    return pd.DataFrame(np.where(value > upper, 1.0, np.where(value < lower, 0.0, np.nan)),
                        index=value.index, columns=value.columns).ffill().fillna(0.0).iloc[-1]


def position_owners(journal: dict) -> dict[str, list[str]]:
    """Which sleeves hold each symbol (Alpaca reports crypto as BTCUSD)."""
    owners: dict[str, list[str]] = {}
    for name, sleeve in journal.get('sleeves', {}).items():
        for sym in list(sleeve.get('shares', {})) + list(sleeve.get('notional', {})):
            owners.setdefault(sym.replace('/', ''), []).append(name)
    return owners


def position_row(p: dict, owners: dict[str, list[str]], stops: dict | None = None) -> dict:
    num = lambda k: float(p[k]) if p.get(k) not in (None, '') else None
    sym = live._crypto_symbol(p['symbol']) if p.get('asset_class') == 'crypto' else p['symbol']
    levels = [v for sleeve in (stops or {}).values() for s, v in sleeve.items() if s == sym and not v['blocked']]
    qty = live._signed_qty(p) if p.get('qty') not in (None, '') else None
    side = 'short' if p.get('side') == 'short' or (qty or 0) < 0 else p.get('side') or ('long' if qty else None)
    return {'symbol': p['symbol'], 'asset_class': p.get('asset_class'), 'side': side, 'qty': qty,
            'avg_entry_price': num('avg_entry_price'), 'current_price': num('current_price'), 'market_value': num('market_value'),
            'cost_basis': num('cost_basis'), 'unrealized_pl': num('unrealized_pl'), 'unrealized_plpc': num('unrealized_plpc'),
            'unrealized_intraday_pl': num('unrealized_intraday_pl'), 'change_today': num('change_today'),
            'owners': owners.get(p['symbol'], ['probe' if p['symbol'] in ('SPY', 'BTCUSD') else 'unassigned']),
            'sl': max((v['stop'] for v in levels), default=None), 'exit_rule': '; '.join(sorted({v['rule'] for v in levels})) or None}


def options_view(rows: list[dict]) -> dict:
    """The strategy account's option positions (``options_fence.split``), kept out of ``positions`` so that no equity
    reader (the desk's book, risk, alerts, the scheduler's fill detector) values, sizes or flags a contract as a
    stock: ``{label, positions: [position_row fields + sleeve, underlying, expiry, right, strike, multiplier]}``. The
    equity verdicts (owners, stops, ``review``) do not apply. Display and accounting only (ADR 0037, #2613)."""
    out = []
    for p in rows:
        row = {k: v for k, v in position_row(p, {}).items() if k not in ('owners', 'sl', 'exit_rule')}
        out.append({**row, 'sleeve': 'options', **(options_fence.occ(p.get('symbol')) or {}),
                    'multiplier': options_fence.MULTIPLIER})
    return {'label': options_fence.LABEL, 'positions': out}


def flag_stale_quotes(api, rows: list[dict], now: datetime) -> None:
    """Mark crypto position rows whose Alpaca mark is stale (``stale_quote: {last_trade_at, reason}``, ``stale_quotes``
    rules), so a flat ``current_price`` / ``change_today`` reads as "no trade", not as "the coin did not move". Display only: an
    unreadable trades feed flags nothing."""
    crypto = {live._crypto_symbol(r['symbol']): r for r in rows if r.get('asset_class') == 'crypto'}
    try:
        stale = live.stale_quotes(api, sorted(crypto), now)
    except Exception:
        return
    for sym, info in stale.items():
        crypto[sym]['stale_quote'] = info


def review_position(row: dict, journal: dict) -> dict:
    """Why we hold this and whether it still makes sense: owner, thesis, target vs held, and a status."""
    sym = row['symbol']
    crypto = row.get('asset_class') == 'crypto'
    key = live._crypto_symbol(sym) if crypto else sym
    thesis = []
    for name in row.get('owners') or []:
        if name == live.AI_SLEEVE:
            ideas = [i for i in (journal.get('ai_ideas') or {}).get('ideas', {}).values() if i['symbol'] == sym]
            thesis += [f"AI idea ({i['side']}, {i.get('status', 'open')}, stop {i['stop_pct']}%, until "
                       f"{live._ts(i.get('horizon_from') or i.get('entered_at') or i['booked_at']) + timedelta(days=i['horizon_days']):%Y-%m-%d}): "
                       f"{i['thesis']}" for i in ideas]
        else:
            try:
                thesis.append(f"{name}: {registry.Experiment.load(name).hypothesis}")
            except Exception:
                thesis.append(name)
    if crypto:
        target = sum(sl.get('notional', {}).get(key, 0.0) for sl in journal.get('sleeves', {}).values())
        held = row.get('market_value') or 0.0
        gap = (held - target) / target if target else None
        status = ('orphan: no strategy wants it; sold at the next crypto session' if not target else
                  'on target' if gap is not None and abs(gap) < 0.25 else
                  f"{'above' if gap and gap > 0 else 'below'} target by {abs(gap or 0.0):.0%} (price drift or partial fill)")
    else:
        target = live.net_shares(journal).get(sym, 0)
        held = row.get('qty') or 0
        status = ('orphan: no strategy wants it; sold at the next session' if not target and held else
                  'on target' if held == target else f'held {held:g} vs target {target:g}: the reconciler or next session closes the gap')
    if (row.get('owners') or []) == ['unassigned']:
        status = 'orphan: not owned by any live strategy (legacy or manual)'
    return {**row, 'target': target, 'thesis': thesis, 'review': status}


def order_row(o: dict) -> dict:
    cid = o.get('client_order_id') or ''
    tag = 'strategy' if cid.startswith('lab-') else 'probe' if cid.startswith('probe-') else 'other'
    num = lambda k: float(o[k]) if o.get(k) not in (None, '') else None
    from lab.desk.evidence import order_ref  # the order's id in /api/evidence?kind=order (SYNC-20260926-C11 on #122)
    return {'ref': order_ref(cid), 'id': o.get('id'),  # the broker's order id: the reconciliation's lifecycle key (#372)
            'symbol': o['symbol'], 'side': o['side'], 'qty': num('qty'), 'notional': num('notional'),
            'filled_qty': num('filled_qty'), 'filled_avg_price': num('filled_avg_price'), 'status': o['status'],
            'type': o.get('type'), 'time_in_force': o.get('time_in_force'), 'submitted_at': o.get('submitted_at'),
            'filled_at': o.get('filled_at'), 'tag': tag, 'asset_class': o.get('asset_class'),
            'position_intent': o.get('position_intent'),  # buy_to_open / sell_to_open (short) / buy_to_close ...
            # Display only (the chart drawer's LMT/STOP lines, #692): the broker's own prices, null when the order
            # has none (a market order) or Alpaca omits them; never inferred.
            'limit_price': num('limit_price'), 'stop_price': num('stop_price')}


def last_good_at(previous: dict | None) -> str | None:
    """When the Alpaca account was last read successfully, from the account job's previous ``status()``."""
    a = (previous or {}).get('account') if isinstance(previous, dict) else None
    if not isinstance(a, dict):
        return None
    return a.get('asOf') if a.get('status') == 'current' else a.get('last_good_at')


def status(previous: dict | None = None) -> dict:
    """Snapshot for the terminal: sleeves, last run and the forward equity curve.

    When an Alpaca read fails, ``account`` is ``{status: 'failed', error, failed_at, last_good_at}`` (never null, never
    the previous read's figures) and ``error`` keeps the exception's type; ``previous`` (the account job's previous
    value) gives ``last_good_at``. The caller marks the job failed (terminal/scheduler.py ``account``)."""
    journal, sleeves = live._journal(), live.passing()
    out = {'configured': live.Alpaca().configured, 'execute': os.environ.get('LAB_LIVE_EXECUTE') == '1', 'crypto_venue': live.CRYPTO_VENUE,
           'strategies': [f"{e.name} ({e.tier}, {e.allocation:.0%})" for e in sleeves], 'sleeves': journal['sleeves'],
           'last': journal.get('last'), 'runs': len(journal['runs']), 'ai_ideas': live.ai_book_view(journal.get('ai_ideas')),
           'crypto_session': live.crypto_session_record(journal, expected=any(live.is_crypto(e) for e in sleeves))}
    fence = live.restore_fence()
    if fence:  # the post-restore entry fence (#373): served only while it stands
        out['restore_fence'] = fence
    api = live.Alpaca()
    if api.configured:
        try:
            hist = api.get('/v2/account/portfolio/history?period=3M&timeframe=1D')
            out['equity'] = [[datetime.fromtimestamp(t, timezone.utc).date().isoformat(), v]
                             for t, v in zip(hist['timestamp'], hist['equity']) if v]
            owners, stops = position_owners(journal), live.stop_levels(journal)
            out['stops'] = stops
            equity_rows, option_rows = options_fence.split(api.get('/v2/positions'))
            out['positions'] = [review_position(position_row(p, owners, stops), journal) for p in equity_rows]
            out['options'] = options_view(option_rows)  # the options sleeve's: never an equity sleeve's or an orphan
            flag_stale_quotes(api, out['positions'], datetime.now(timezone.utc))
            out['orders'] = [order_row(o) for o in api.get('/v2/orders?status=all&limit=100&direction=desc&nested=false')]
            a = api.get('/v2/account')
            num = lambda k: float(a[k]) if a.get(k) not in (None, '') else None
            eq, leq = num('equity'), num('last_equity')
            out['account'] = {'status': 'current', 'asOf': datetime.now(timezone.utc).isoformat(), 'currency': 'USD',
                              'paper': True, 'equity': eq, 'cash': num('cash'), 'buyingPower': num('buying_power'),
                              'positionMarketValue': num('long_market_value'),
                              'shortMarketValue': num('short_market_value'),
                              'lastEquity': leq,  # the prior close: the baseline of every "today" figure
                              'dayChangeUSD': (eq - leq) if (eq is not None and leq is not None and a.get('last_equity')) else None}
        except Exception as e:
            out['error'] = type(e).__name__
            out['account'] = {'status': 'failed', 'error': live.failure_text(e),
                              'failed_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                              'last_good_at': last_good_at(previous)}
    capi = live.crypto_api(api)
    if capi is not api and capi.configured:  # the crypto venue's own positions and account (ADR 0010): not Alpaca's
        try:
            owners, stops = position_owners(journal), live.stop_levels(journal)
            a = capi.get('/v2/account')
            out['venue_positions'] = {'venue': live.CRYPTO_VENUE, 'status': 'current',
                                      'asOf': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                                      'equity': live._num(a.get('equity')), 'lastEquity': live._num(a.get('last_equity')),
                                      'positions': [review_position(position_row(p, owners, stops), journal) for p in capi.get('/v2/positions')]}
        except Exception as e:
            out['venue_positions'] = {'venue': live.CRYPTO_VENUE, 'status': 'failed', 'error': live.failure_text(e)}
    return out


from lab.trading import live  # noqa: E402 - bottom import, see the split plan

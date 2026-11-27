"""What the desk says now and the light desk payload: the Kalshi block's counts, the one-line "now", the rows' mark
facts, the plan as served with its bars and 24/7 moves, the light desk built from a full one, and the AI-ideas
sleeve's forward record: moved out of terminal/service.py (#3390, after the split plan #2491). terminal/service.py
binds every name here back. A leaf: it never imports service. It reads the clock where a caller hands it no time, so
a test that freezes ``service.datetime`` freezes this module's too (tests/test_split_guard.py ``ALLOW``)."""

from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
import marketdata
from view_common import OPEN_STATUSES
from view_common import _utc_at
from view_common import _when
from view_common import symbol_key
from view_day import cash_parts
from view_day import day_parts
from view_day import sleeves_unfilled
from view_desk import CLOSED_IDEA_FIELDS
from view_desk import DESK_ROWS
from view_desk import _f
from view_desk import _filled
from view_desk import _slim_sleeves
from view_desk import _veto_fields
from view_desk import _with_drivers
from view_desk import crypto_bar
from view_desk import desk_orders
from view_desk import method_agreement
from view_desk import owner_theses
from view_desk import slim_forecast
from view_desk import slim_intel
from view_desk import slim_kalshi
from view_desk import slim_ledger
from view_desk import us_bar
from view_desk import veto_record
from view_desk import with_venue
from view_hedge import _coins
from view_hedge import _et
from view_hedge import _money
from view_hedge import _short
from view_hedge import bet_coin
from view_hedge import hedge_view
from view_lists import quiet_activity
from view_marks import coin_mark
from view_marks import marks_status
from view_marks import named_positions
from view_marks import position_index
from view_marks import top_positions
from view_marks import us_mark


KALSHI_COUNT_WINDOW = ("every demo order since the Kalshi book began: entries the bot sent (skipped entries and exits are "
                       "counted apart), the same rows /api/list?kind=kalshi_orders pages")


def kalshi_counts(orders, now=None, held=()):
    """The Kalshi block's counts from one pass over ``orders`` (every demo order, newest first), over one window
    (``counts.window``). *Sent*: an entry whose status is not ``skipped``; *with fills*: sent and reports a fill.
    ``sent`` and ``with_fills`` are the headline; ``by_scanner`` the same per scanner (sums equal them;
    ``ai_forecast_<author>`` rows say ``part_of: 'ai_forecast'`` and are not added again); ``total`` every row the
    list pages (``counts.rows``); ``sent_24h`` / ``filled_24h`` over the 24 h before the read (the stamp is not
    served, to keep 304s); ``sources``: which scanner last ordered each ``held`` ticker."""
    from lab.scanners import engine as scanners
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=1)).isoformat(timespec='seconds')
    by_scanner, sources, counts = {}, {}, {'rows': 0, 'entries': 0, 'exits': 0, 'skipped': 0, 'sent': 0, 'with_fills': 0,
                                           'sent_24h': 0, 'filled_24h': 0}
    held = set(held)
    for o in orders or []:
        counts['rows'] += 1
        kind, status, scanner = o.get('kind'), str(o.get('status') or ''), o.get('scanner')
        if scanner and o.get('ticker') in held:
            sources.setdefault(o['ticker'], scanner)
        if kind != 'entry':
            counts['exits'] += kind == 'exit'
            continue
        counts['entries'] += 1
        if status.startswith('skipped'):
            counts['skipped'] += 1
            continue
        filled = (o.get('filled') or 0) > 0 or _filled(status)
        recent = str(o.get('at') or '')[:19] >= since[:19]
        counts['sent'] += 1
        counts['with_fills'] += filled
        counts['sent_24h'] += recent
        counts['filled_24h'] += recent and filled
        keys = [scanner]
        if scanner == 'ai_forecast' and o.get('meta') is not None:  # split by author, as the scorecards are
            try:
                fid = json.loads(o['meta'] or '{}').get('forecast_id')
            except (ValueError, AttributeError):
                fid = None
            keys.append(f'ai_forecast_{scanners.ai_author(fid)}')
        for key in keys:
            b = by_scanner.setdefault(key, {'sent': 0, 'filled': 0, **({'part_of': 'ai_forecast'} if key != scanner else {})})
            b['sent'] += 1
            b['filled'] += filled
    return {'sent': counts['sent'], 'with_fills': counts['with_fills'], 'total': counts['rows'], 'by_scanner': by_scanner,
            'sent_24h': counts['sent_24h'], 'filled_24h': counts['filled_24h'], 'sources': sources,
            'fill_rate_label': 'demo book, not evidence', 'counts': {**counts, 'window': KALSHI_COUNT_WINDOW}}


SESSION_TEXT = {'ny_open': 'New York open', 'london_ny_overlap': 'London–New York overlap', 'new_york': 'New York session',
                'london': 'London session', 'tokyo': 'Tokyo session', 'off_hours': 'Between sessions'}


US_SESSION = {'pre': 'US pre-market', 'regular': 'US market open', 'after': 'US after-hours', 'closed': 'US market closed'}


def compose_now(account=None, kalshi=None, plan=None, hedge=None, state=None, intel=None, now=None):
    """What the bot is doing now, specific enough to act on: the trading day, holdings and today's P&L, the hedge,
    what is working, what is next. Pure: every input is a job value (or the same shape from a saved desk payload)."""
    from lab.desk.regime import usable_session
    now = now or datetime.now(timezone.utc)
    account, kalshi, plan, state, intel = (x if isinstance(x, dict) else {} for x in (account, kalshi, plan, state, intel))
    hv = hedge if isinstance(hedge, dict) and 'coins' in hedge else hedge_view(hedge, kalshi)
    parts, focus, nxt = [], [], []
    # 1. Where we are in the trading day.
    where = SESSION_TEXT.get(state.get('label'), 'Session unknown')
    us = US_SESSION.get(intel.get('session')) if intel.get('session') in ('pre', 'after') else None
    parts.append({'k': 'session', 'text': where + (f", {us}" if us else '')
                  + (' (peak: Kalshi crypto re-priced every minute)' if state.get('peak') else '')})
    # 2. The Alpaca book: what is held, what it made today and who led.
    positions = [p for p in account.get('positions') or [] if isinstance(p, dict)]
    if positions:
        crypto = sum(1 for p in positions if p.get('asset_class') == 'crypto')
        us_n = len(positions) - crypto
        etf = all(any(str(o).startswith('etf') for o in p.get('owners') or []) for p in positions if p.get('asset_class') != 'crypto')
        shorts = sum(1 for p in positions if str(p.get('side')).lower() == 'short' or (_f(p.get('qty')) or 0) < 0)
        held = ' and '.join(x for x in (f"{crypto} coin{'s' if crypto != 1 else ''}" if crypto else '',
                                         f"{us_n} {'ETF' if etf else 'US stock/ETF'}{'s' if us_n != 1 else ''}" if us_n else '') if x)
        day = [(_f(p.get('unrealized_intraday_pl')), p) for p in positions]
        known = [(v, p) for v, p in day if v is not None]
        text = f"Holding {held}" + (f" ({shorts} short)" if shorts else '')
        if known:
            total = sum(v for v, _ in known)
            lead_v, lead = max(known, key=lambda x: abs(x[0]))
            text += f": {_money(total)} today, {'led by' if lead_v * total > 0 else 'biggest mover'} {_short(lead['symbol'])} {_money(lead_v)}"
        else:
            text += f": {_money(sum(_f(p.get('unrealized_pl')) or 0 for p in positions))} open P&L"
        parts.append({'k': 'book', 'text': text})
        # The stop closest to being hit, and the biggest position, as concrete things to watch.
        dist = []
        for p in positions:
            price, sl = _f(p.get('current_price')), _f(p.get('sl'))
            if price and sl:
                short = str(p.get('side')).lower() == 'short'
                dist.append(((sl - price) / price if short else (price - sl) / price, p, sl))
        if dist:
            d, p, sl = min(dist, key=lambda x: x[0])
            focus.append(f"Nearest stop: {_short(p['symbol'])} {d:.1%} away (stop {sl:,.2f})")
        equity = _f((account.get('account') or {}).get('equity'))
        big = max(positions, key=lambda p: abs(_f(p.get('market_value')) or 0))
        if _f(big.get('market_value')):
            focus.append(f"Largest: {_short(big['symbol'])} {_money(abs(big['market_value']), signed=False)}"
                         + (f" ({abs(big['market_value']) / equity:.0%} of equity)" if equity else ''))
    elif isinstance(account.get('account'), dict) and account['account'].get('error'):
        # #129: a failed read is unknown, never "flat"
        parts.append({'k': 'book', 'text': f"Alpaca book unknown: the account read failed ({account['account']['error']})"})
    else:
        cash = _f((account.get('account') or {}).get('cash'))
        parts.append({'k': 'book', 'text': 'Alpaca book flat' + (f" (cash {_money(cash, signed=False)})" if cash else '')})
    # 3. Kalshi: the crypto bets with their perp hedge, and any other bets.
    kpos = [p for p in kalshi.get('positions') or [] if isinstance(p, dict)]
    by_coin = {}
    for p in kpos:
        c = bet_coin(p.get('ticker'))
        if c:
            by_coin.setdefault(c, []).append(p)
    # Bets and perps are matched per coin. Perps on a coin with no bets are the trend sleeves' mirror or left unwinding.
    rows = {g['coin']: g for g in hv['coins'] if isinstance(g, dict)}
    hedge_unknown = hv.get('state') == 'unknown'
    unwinding = [g for g in hv['coins'] if g.get('state') == 'unwinding' and g.get('perp_contracts')]
    perp = lambda g: f"{'−' if g['perp_contracts'] < 0 else '+'}{abs(g['perp_contracts']):,.0f} {g['coin']}-perp"
    if kalshi.get('error'):  # the latest demo read failed: say so rather than describe last hour's bets
        parts.append({'k': 'kalshi', 'text': 'Kalshi demo: account read failed; balance and bets unknown'})
    elif by_coin or unwinding or hedge_unknown:
        bits = []
        for c, bets in sorted(by_coin.items()):
            times = sorted({_et(b.get('close_time')) for b in bets if b.get('close_time')} - {''})
            bit = f"{len(bets)} {c}{' ' + times[0] if len(times) == 1 else ''} bet{'s' if len(bets) != 1 else ''}"
            g = rows.get(c) or {}
            if hedge_unknown:
                pass  # said once below, with no figure from the failed run
            elif g.get('perp_contracts') and not str(g.get('state') or '').startswith('unhedged'):
                bit += f" hedged with {perp(g)}" + (f" (net {_coins(g['net_coins'])} {c})" if g.get('net_coins') is not None else '')
            else:
                bit += ', unhedged' + (f" ({_coins(g['bet_coins'])} {c} exposure)" if g.get('bet_coins') is not None else '')
            bits.append(bit)
        text = 'Kalshi: ' + ('; '.join(bits) if bits else 'no crypto bets open')
        if hedge_unknown:
            when = _et(hv.get('failed_at'), True, now)
            text += f"; perps hedge unknown (hedge job failed{' ' + when if when else ''})"
        elif unwinding:
            text += '; ' + ', '.join(perp(g) for g in unwinding) + ' left unwinding'
        others = len(kpos) - sum(len(v) for v in by_coin.values())
        if others:
            text += f"; {others} other bet{'s' if others != 1 else ''}"
        parts.append({'k': 'kalshi', 'text': text})
    elif kpos:
        parts.append({'k': 'kalshi', 'text': f"Kalshi: {len(kpos)} bet{'s' if len(kpos) != 1 else ''} open"})
    # 4. Orders still working.
    resting = kalshi.get('resting_orders') or []
    working = [o for o in account.get('orders') or [] if isinstance(o, dict) and o.get('status') in OPEN_STATUSES]
    if resting or working:
        w = [f"{len(resting)} Kalshi" if resting else '', f"{len(working)} Alpaca" if working else '']
        parts.append({'k': 'orders', 'text': f"{len(resting) + len(working)} order{'s' if len(resting) + len(working) != 1 else ''} working ({', '.join(x for x in w if x)})"})
    # 5. What comes next.
    future = lambda at: bool(_when(at)) and _when(at).tzinfo is not None and _when(at) > now

    def session_line(orders, label):
        orders = orders or []
        if not orders:
            return f"{label}: no orders needed"
        names = [f"{o.get('side')} {_short(o.get('symbol'))}" for o in orders[:4]]
        return f"{label}: {len(orders)} order{'s' if len(orders) != 1 else ''} ({', '.join(names)}{', …' if len(orders) > 4 else ''})"
    if future(plan.get('session_at')):
        nxt.append({'what': session_line(plan.get('orders'), f"US {plan.get('session') or 'equity'} session"), 'at': plan['session_at'], 'kind': 'bot'})
    crypto_plan = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    if future(crypto_plan.get('session_at')):
        # a buy the price guard holds is in the plan's ``held_buys``, not its orders: the "next" line says 'held unless
        # fresh' too
        held = {s: h for s, h in (crypto_plan.get('held_buys') or {}).items() if isinstance(h, dict)} \
            if isinstance(crypto_plan.get('held_buys'), dict) else {}
        line = session_line(crypto_plan.get('orders'), 'Crypto rebalance')
        if not usable_session(crypto_plan):  # #3049: no plan (e.g. waiting for the venue baseline), not 0 orders
            line = 'Crypto rebalance: plan unavailable'
        elif held:
            status = next((h.get('status') for h in held.values() if h.get('status')), None) or 'held unless fresh'
            names = ', '.join(_short(s) for s in list(held)[:4]) + (', …' if len(held) > 4 else '')
            line = (f"Crypto rebalance: no orders sent" if not crypto_plan.get('orders') else line) \
                + f"; {len(held)} buy{'s' if len(held) != 1 else ''} {status} ({names})"
        skipped = crypto_plan.get('seed_sales_skipped')
        if isinstance(skipped, dict) and skipped:  # a sale the bot does not plan: the venue's seed, not a position
            line += f"; {len(skipped)} sale{'s' if len(skipped) != 1 else ''} skipped, demo seed ({', '.join(_short(s) for s in list(skipped)[:4])})"
        nxt.append({'what': line, 'at': crypto_plan['session_at'], 'kind': 'bot'})
    settle = {}
    for p in kpos:
        if future(p.get('close_time')):
            settle.setdefault(p['close_time'], []).append(p)
    for at, ps in sorted(settle.items())[:2]:
        coins_ = sorted({bet_coin(p.get('ticker')) or 'event' for p in ps})
        nxt.append({'what': f"{len(ps)} Kalshi {'/'.join(coins_)} bet{'s' if len(ps) != 1 else ''} settle", 'at': at, 'kind': 'bot'})
    for c in (intel.get('calendar') or [])[:6]:
        if isinstance(c, dict) and future(c.get('at')) and (_when(c['at']) - now).total_seconds() < 7 * 86400:
            nxt.append({'what': f"{c.get('label')}" + (f" (Kalshi expects {c['central']})" if c.get('central') else ''), 'at': c['at'], 'kind': 'macro'})
            if len([x for x in nxt if x['kind'] == 'macro']) >= 2:
                break
    # No scanner cadence: how often a shadow scanner looks is not something the bot does to the book. ``session`` still
    # says when the peak is on.
    nxt.sort(key=lambda x: x['at'])
    soon = [f"{x['what'].split(':')[0].split(' (')[0]} {_et(x['at'], True, now)}" for x in nxt if x['kind'] == 'bot'][:2]
    if soon:
        parts.append({'k': 'next', 'text': 'Next: ' + ', '.join(soon)})
    macro = next((c for c in intel.get('calendar') or [] if isinstance(c, dict) and future(c.get('at'))), None)
    if macro and (_when(macro['at']) - now).total_seconds() < 2 * 86400:
        focus.append(f"{macro.get('label')} {_et(macro['at'], True, now)}" + (f": Kalshi expects {macro['central']}" if macro.get('central') else ''))
    if intel.get('sentiment') and intel.get('sentiment') != 'Unknown':
        focus.append(f"Tape: {intel['sentiment']}")
    return {'headline': ' · '.join(p['text'] for p in parts) + '.', 'parts': parts, 'focus': focus[:4], 'next': nxt[:6]}


# Top-level keys /api/desk never serves (#538): inputs of its projections, built in ``desk()`` and dropped by
# ``light_desk``, and keys no reader uses. Saved production fixtures still carry them, so ``light_desk`` drops them
# there too.
DESK_UNSERVED = frozenset({'hedge_job', 'hedge_at', 'hedge_error', 'sleeve_valuations', 'sleeve_valuations_error',
                           'sleeve_history', 'scorecard_curves', 'stop_levels', 'ai_ratings',
                           'market_read', 'dev', 'sessions', 'paper', 'opportunities', 'counts', 'last_signal', 'rows'})


def row_marks(positions, account, snapshot, at=None):
    """``{symbol_key: fields}`` that ``position_index`` adds (``marks``) and ``day_parts`` uses: ``us_mark``'s fields
    on every US row (from ``account``'s ``asOf``) and ``mark_ref`` on a stale coin with a servable quote.
    ``snapshot`` is ``marketdata.marks()``; ``at`` the response time."""
    a = account if isinstance(account, dict) else {}
    as_of = _utc_at(a.get('asOf')) if a.get('status') == 'current' and not a.get('error') else None
    session = marketdata.nyse_session(as_of) if as_of else None
    snap = snapshot if isinstance(snapshot, dict) else {}
    at = at or datetime.now(timezone.utc)
    out = {}
    for p in positions or []:
        if not isinstance(p, dict) or not p.get('symbol'):
            continue
        if p.get('asset_class') == 'crypto':
            ref = coin_mark(p, snap.get('quotes'), at)
            if ref:
                out[symbol_key(p['symbol'])] = {'mark_ref': ref}
        else:
            out[symbol_key(p['symbol'])] = us_mark(p, as_of, session, snap.get('closes'))
    return out


OVERNIGHT_FRESH_S = 900  # a 24/7 reading older than this at the plan's read time is served as stale (#2916)


def overnight_move(symbol, side, tokenized, at=None):
    """The 24/7 move of a planned stock or ETF order's symbol since the prior regular close (#2916 step 1, display only:
    nothing that orders or sizes reads it), from the desk's ``tokenized`` block (``lab.scanners.tokenized.gap_signals``):
    ``{gap_bp, bp, venue, token, close_date, as_of, stale}``. ``gap_bp`` is the raw move; ``bp`` is signed for the
    order, positive when it moved in the plan's favour (a buy that got cheaper, a sell that got dearer). ``stale``: the
    reading is more than ``OVERNIGHT_FRESH_S`` older than ``at``. No reading: ``{bp: None, reason}``, never 0 (a block
    with ``pending``, no read yet, says so: ``terminal/service.py`` ``tokenized_view``)."""
    block = tokenized if isinstance(tokenized, dict) else {}
    if block.get('error'):
        return {'bp': None, 'reason': f"24/7 marks unreadable: {str(block['error'])[:80]}"}
    sym = str(symbol or '').upper()
    row = (block.get('symbols') or {}).get(sym)
    if not isinstance(row, dict) or not isinstance(row.get('overnight_gap_bp'), (int, float)):
        from lab.scanners import tokenized as tk
        skipped = (block.get('reference_skipped') or {}).get(sym)
        return {'bp': None, 'reason': 'not tokenized' if sym not in tk.DEFAULT_SYMBOLS else
                f"24/7 marks {block['pending']}" if block.get('pending') else
                f'no 24/7 move: {skipped}' if skipped else 'no 24/7 mark'}
    gap = float(row['overnight_gap_bp'])
    as_of, now = _utc_at(block.get('as_of')), _utc_at(at) or datetime.now(timezone.utc)
    return {'gap_bp': round(gap, 1), 'bp': round(-gap if side == 'buy' else gap, 1), 'venue': row.get('venue'),
            'token': row.get('token_symbol'), 'close_date': row.get('prev_close_date'), 'as_of': block.get('as_of'),
            'stale': as_of is None or (now - as_of).total_seconds() > OVERNIGHT_FRESH_S}


def slim_plan(preview, stale=None, at=None, sleeves=None, positions=None, tokenized=None):
    """The plan without most signal inputs (``EXPLAIN_KEPT`` stays; the rest is /api/detail?kind=plan), plus ``bar``
    (``us_bar``) and crypto ``bar`` (``crypto_bar``) at the earliest of ``at`` and the plan's time. Each order
    gains ``drivers`` (``order_drivers``), and each crypto order on a stale row its ``stale_quote`` (``stale``).
    With ``tokenized`` (the desk's 24/7 block) each stock or ETF order also gains ``overnight`` (``overnight_move``).
    An order's ``why`` and ``sleeves`` stay as written."""
    if not isinstance(preview, dict) or not isinstance(preview.get('value'), dict):
        return preview
    v = dict(preview['value'])
    times = [t for t in (_utc_at(at) or datetime.now(timezone.utc), _utc_at(v.get('computed_at')), _utc_at(preview.get('at'))) if t]
    v['bar'] = us_bar(v.get('sleeves'), min(times))
    if isinstance(v.get('sleeves'), dict):
        v['sleeves'] = _slim_sleeves(v['sleeves'])
    if isinstance(v.get('orders'), list):
        v['orders'] = _with_drivers(v['orders'], sleeves, positions=positions)
        if tokenized is not None:
            v['orders'] = [{**o, 'overnight': overnight_move(o.get('symbol'), o.get('side'), tokenized, at)}
                           if isinstance(o, dict) else o for o in v['orders']]
    if isinstance(v.get('crypto'), dict):
        crypto = v['crypto']
        v['crypto'] = {**crypto, 'sleeves': _slim_sleeves(crypto.get('sleeves')), 'bar': crypto_bar(crypto, min(times)),
                       **({'orders': _with_drivers(crypto.get('orders'), sleeves, stale, positions, True)} if 'orders' in crypto else {})}
    return {**preview, 'value': v, 'slim': True}


def _derived(full, now=None):
    """What a full desk payload implies: the Alpaca orders sent in the last day (``venues[]``), and per Kalshi scanner
    the orders sent and filled and the held tickers it opened (``kalshi_trading``, when the payload does not carry
    them)."""
    since = (now or datetime.now(timezone.utc)) - timedelta(days=1)

    def recent(at):
        t = _when(at) if at else None
        return bool(t and t.tzinfo and t > since)
    acc, trading = full.get('accounts') or {}, full.get('kalshi_trading') or {}
    # the same count path as the live block (``kalshi_counts``), over the orders the payload carries (newest first)
    held = [p.get('ticker') for p in (acc.get('kalshi_demo') or {}).get('positions') or [] if isinstance(p, dict)]
    counts = kalshi_counts(trading.get('orders') or [], now=now, held=held)
    alpaca_sent = sum(1 for o in acc.get('alpaca_orders') or [] if recent(o.get('submitted_at')))
    return {'alpaca_sent_24h': alpaca_sent, 'by_scanner': counts['by_scanner'], 'sources': counts['sources']}


def light_desk(full, derived=None, fees=None, closed=None, marks=None):
    """The desk payload from a full one: summaries and first rows, without ``DESK_UNSERVED``; ``derived`` overrides
    what the shortened lists imply. Built here so a saved payload gets them too: ``positions_index`` stops and
    ``stop_state``, the plan's bars, drivers and stale flags (``slim_plan``), ``day_parts`` and ``cash_parts``,
    and on a current read ``accounts.sleeves[].unfilled``. With ``marks`` (``marketdata.marks()``) rows carry mark
    facts, ``day_parts`` splits ``etf_open`` and ``accounts.marks_status`` is set (a saved payload keeps its own,
    else null). ``accounts.alpaca_positions`` is the ``DESK_ROWS['positions']`` largest by open P&L;
    ``accounts.alpaca_positions_total`` counts every position and ``positions_index`` lists them all."""
    n, d = DESK_ROWS, derived or _derived(full)
    acc = dict(full.get('accounts') or {})
    positions, orders = named_positions(acc.get('alpaca_positions')), acc.get('alpaca_orders') or []
    stale = {symbol_key(p.get('symbol')): p['stale_quote'] for p in positions
             if isinstance(p, dict) and p.get('asset_class') == 'crypto' and p.get('stale_quote')}
    strategy = acc.get('alpaca_strategy')
    current = isinstance(strategy, dict) and strategy.get('status') == 'current' and not strategy.get('error')
    every = acc['positions_index'] if isinstance(acc.get('positions_index'), list) else positions  # a saved light desk: all rows
    if current and isinstance(acc.get('sleeves'), dict) and not any(isinstance(s, dict) and 'unfilled' in s for s in acc['sleeves'].values()):
        acc['sleeves'] = sleeves_unfilled(acc['sleeves'], every)
    if isinstance(acc.get('sleeves'), dict):  # each sleeve's state from the one sleeve list (lab/desk/sleeves.py, #3011)
        from lab.desk import sleeves as sleeve_list
        acc['sleeves'] = sleeve_list.with_state_map(acc['sleeves'], sleeve_list.cached())
    at = _utc_at(full.get('at')) or datetime.now(timezone.utc)
    facts = row_marks(positions, strategy, marks, at) if marks is not None else None
    status = marks_status(marks) if marks is not None else None
    acc['marks_status'] = status if marks is not None else acc.get('marks_status')
    if isinstance(strategy, dict) and 'day_parts' not in strategy:
        parts = day_parts(strategy, positions, fees, closed, facts, status)
        if parts is not None:
            acc['alpaca_strategy'] = strategy = {**strategy, 'day_parts': parts}
    if isinstance(strategy, dict) and 'cash_parts' not in strategy:
        parts = cash_parts(strategy, every, acc.get('sleeves'), (full.get('plan') or {}).get('value'))
        if parts is not None:
            acc['alpaca_strategy'] = {**strategy, 'cash_parts': parts}
    strategy = acc.get('alpaca_strategy')
    if isinstance(strategy, dict) and 'invested' not in strategy:  # gross and ex cash equivalents, one read (lab/desk/book.py)
        from lab.desk import book
        acc['alpaca_strategy'] = {**strategy, 'invested': book.invested(strategy, every)}
    ideas = (acc.get('ai_ideas') or {}).get('ideas') if isinstance(acc.get('ai_ideas'), dict) else None
    trading = full.get('kalshi_trading')
    if isinstance(trading, dict):
        held = {p.get('ticker') for p in (acc.get('kalshi_demo') or {}).get('positions') or []}
        trading = trading | {'orders': (trading.get('orders') or [])[:n['kalshi_orders']],
                             'by_scanner': trading.get('by_scanner', d['by_scanner']),
                             'sources': {t: s for t, s in trading.get('sources', d['sources']).items() if t in held}}
    # the hedge view below carries the hedge job's error; alphas[] carries the valuation series and its read error (meta)
    out = {**{k: v for k, v in full.items() if k not in DESK_UNSERVED},
            'accounts': acc | {'alpaca_positions': top_positions(positions, n['positions']),
                               'alpaca_positions_total': len(positions),  # the list above is the 8 largest; positions_index has every row
                               'positions_index': position_index(positions, full.get('stop_levels'), acc.get('sleeves'), ideas, facts, status),
                               'theses': owner_theses(positions),
                               'alpaca_orders': desk_orders(orders, n['orders']), 'kalshi_demo': slim_kalshi(acc.get('kalshi_demo'), n['kalshi_fills'])},
            'plan': slim_plan(full.get('plan'), stale, full.get('at'), acc.get('sleeves'), every, full.get('tokenized')),
            'activity': [with_venue(r) for r in [r for r in full.get('activity') or [] if not quiet_activity(r)][:n['activity']]],
            'news': (full.get('news') or [])[:n['news']],
            'ledger': slim_ledger(full.get('ledger'), n['trades']),
            'forecasts': [slim_forecast(f) for f in full.get('forecasts') or [] if isinstance(f, dict)],
            'kalshi_trading': trading, 'intel': slim_intel(full.get('intel'), n['screener'], n['intel_news'], acc.get('alpaca_positions')), 'brief': full.get('brief'),
            'hedge': hedge_view(full.get('hedge_job'), acc.get('kalshi_demo'), full.get('hedge_at'), full.get('hedge_error'))}
    return out | {'agreement': method_agreement(out)}


def ai_tbills():
    """The AI scorecard's T-bills: ``(cash, tbill)``, the drift job's FRED DTB3 rows as ``lab.research.drift.accrual`` (the
    basis of ``alphas[].vs_tbills``) and ``{rate, as_of, source, basis, reason}`` (the latest rate and its date; a
    ``reason`` before the job's first read since the service started). Never a fetch."""
    from lab.research import drift
    rows = drift.cached()
    tbill = {'rate': rows[-1][1] if rows else None, 'as_of': rows[-1][0] if rows else None, 'source': drift.TBILL_SOURCE,
             'basis': drift.TBILL_BASIS, 'reason': None if rows else f'no {drift.SERIES} read yet by the drift job'}
    return drift.accrual(rows), tbill


def slim_ai_ideas(book, closed_n=200, vetoes=None, tbills=None):
    """The AI-ideas sleeve's forward record: open ideas, the newest ``closed_n`` closed ones (``CLOSED_IDEA_FIELDS`` only;
    ``realized_before`` plus their ``pnl`` is ``realized`` while ``closed_total`` fits) and totals. Labelled paper and unproven,
    priced from fills (``lab.trading.live``), net of stressed costs. Ideas awaiting entry are ``pending``; never-filled
    ones and snapshot-priced records are not part of it.

    With ``vetoes`` (``veto_record``), ``veto_n``/``veto_rate`` are the record's since recording began; the latest
    post's share stays at ``accounts.ai_ideas.veto_rate`` (there ``veto_n`` is the post's idea count).

    ``scorecard`` (``lab.analyst.scorecard``) is built here once, on the booked ideas, with T-bills from ``tbills``
    (``ai_tbills``, read when None); ``analyst.learning.scorecard`` is this one."""
    if not isinstance(book, dict):
        return None
    from lab.analyst import scorecard as analyst_scorecard
    everything = [c for c in book.get('closed') or [] if isinstance(c, dict)]
    closed = [c for c in everything if c.get('status', 'closed') == 'closed']
    pnl = [c.get('pnl') or 0 for c in closed]
    ideas = [i for i in (book.get('ideas') or {}).values() if isinstance(i, dict)]
    return {'label': 'AI ideas · unproven · paper', 'priced_from': 'fills of the bot’s orders (VWAP), net of stressed costs',
            'open': [i for i in ideas if i.get('status', 'open') != 'pending'], 'pending': [i for i in ideas if i.get('status') == 'pending'],
            'closed': [{k: c[k] for k in CLOSED_IDEA_FIELDS if k in c} for c in closed[-closed_n:][::-1]], 'closed_total': len(closed),
            'realized_before': round(float(book.get('realized_before') or 0), 2),
            'not_filled': sum(c.get('status') == 'not filled' for c in everything),
            'realized': round(float(book.get('realized_before') or 0) + sum(pnl), 2),
            'gross_realized': round(sum(c.get('gross_pnl', c.get('pnl') or 0) for c in closed), 2), 'wins': sum(p > 0 for p in pnl),
            'scorecard': analyst_scorecard.build(closed, *(tbills or ai_tbills())),
            'killed': book.get('killed'),
            **{k: book[k] for k in ('alpha', 'veto_rate', 'veto_n', 'limits', 'exit_reviews_ignored') if k in book},
            **(_veto_fields(veto_record(vetoes, book)) if vetoes is not None else {})}

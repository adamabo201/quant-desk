"""_ai_class, ai_idea_pnl, BENCH_FILL_MINUTE, BENCH_OPEN_CROSS and more: moved out of lab/trading/live.py (the split
plan, #2491). lab/trading/live.py binds every name here back."""
from __future__ import annotations

from datetime import datetime
from datetime import time as dtime
from datetime import timedelta
from lab.analyst import vetoes
from lab.research import registry
from lab.trading import pretrade
from lab.trading import safety
from typing import Any
import logging
import urllib.request

log = logging.getLogger('lab.trading.live')


def _ai_class(symbol: str) -> str:
    from lab.desk.intel import OVERVIEW
    etfs = registry.ETFS | {s for group in OVERVIEW.values() for s in group}
    return 'etf' if symbol in etfs else 'stock'


def ai_idea_pnl(idea: dict, exit_price: float, at: str, bench_exit: float | None = None) -> dict:
    """An idea's P&L between its entry fill price and ``exit_price``: gross, the stressed costs of
    both sides (AI_COST_BPS) plus stressed borrow on a short for the days held, and net. With the
    benchmark's price at entry (``bench_entry``: SPY at the entry fill's minute, see ``bench_at``) and at
    exit, also the benchmark's return and the idea's alpha: net return minus the same-side SPY return."""
    sign, q, entry = (1 if idea['side'] == 'long' else -1), idea['shares'], idea['entry_price']
    kind = _ai_class(idea['symbol'])
    gross = sign * (exit_price - entry) * q
    costs = (entry + exit_price) * q * live.AI_COST_BPS[kind] / 1e4
    if sign < 0:
        days = max(0.0, (live._ts(at) - live._ts(idea['entered_at'])).total_seconds() / 86400)
        costs += entry * q * registry.BORROW[kind] * days / 365
    out = {'gross_pnl': round(gross, 2), 'costs': round(costs, 2), 'pnl': round(gross - costs, 2),
           'gross_return_pct': round(sign * (exit_price / entry - 1) * 100, 3),
           'return_pct': round((gross - costs) / (entry * q) * 100, 3)}
    if idea.get('bench_entry') and bench_exit:
        bench = (bench_exit / idea['bench_entry'] - 1) * 100
        out.update(bench_return_pct=round(bench, 3), alpha_pct=round(out['return_pct'] - sign * bench, 3))
    return out


# Benchmark bases (``bench_at``), from the most to the least comparable. An idea's alpha is filed under its least
# comparable leg (``alpha_basis``); the record's headline alpha uses fill-minute ideas only (``_alpha_stats``).
BENCH_FILL_MINUTE = 'fill-minute bar'


BENCH_OPEN_CROSS, BENCH_CLOSE_CROSS = 'auction: open bar', 'auction: close bar'


BENCH_FALLBACK = 'latest trade'


BENCH_ORDER = (BENCH_FILL_MINUTE, BENCH_OPEN_CROSS, BENCH_CLOSE_CROSS, BENCH_FALLBACK)


REGULAR_HOURS = (dtime(9, 30), dtime(16, 0))  # New York; Alpaca's calendar says when a day closes early (13:00)


FALLBACK_REVIEW_AFTER, FALLBACK_REVIEW_SHARE = 20, 0.20  # deploy review: >20% fallbacks after 20 ideas -> better SPY prices


def auction_minutes(api, day) -> dict:
    """{New York minute: tag} of ``day``'s opening and closing crosses, from Alpaca's calendar (so an early close's
    13:00 cross is one); the regular 09:30 / 16:00 when the calendar cannot be read or has no row for the day."""
    opens, closes = REGULAR_HOURS
    try:
        rows = api.get(f'/v2/calendar?start={day.isoformat()}&end={day.isoformat()}') or []
        row = next((r for r in rows if isinstance(r, dict) and r.get('date') == day.isoformat()), None)
        if row:
            def _parse_hm(val: str) -> dtime:
                parts = [int(p) for p in val.split(':')[:2]]
                return dtime(parts[0], parts[1])
            opens, closes = (_parse_hm(str(row[k])) for k in ('open', 'close'))
    except Exception:
        pass
    return {opens: BENCH_OPEN_CROSS, closes: BENCH_CLOSE_CROSS}


def bench_at(api, at, fallback: float | None) -> tuple[float | None, str | None]:
    """The benchmark (SPY) at a fill's minute: the VWAP (else close) of the IEX 1-minute bar that contains
    ``at``. A fill in the opening or closing auction's minute (09:30 / 16:00 New York, or the early close's
    13:00, from ``auction_minutes``) is tagged ``auction: open bar`` / ``auction: close bar``: that bar mixes the
    cross with continuous trades, so its alpha is reported apart. Without a time or a bar for that minute (feed
    gap, API error), ``fallback`` (SPY's latest trade now), and the basis says which one was used."""
    if at:
        t = live._ts(at).replace(second=0)
        q = urllib.parse.urlencode({'timeframe': '1Min', 'start': t.strftime('%Y-%m-%dT%H:%M:%SZ'),
                                    'end': (t + timedelta(seconds=59)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'feed': 'iex', 'limit': 5})
        try:
            bars = (api._call(f'{live.DATA_API}/v2/stocks/{live.AI_BENCHMARK}/bars?{q}') or {}).get('bars') or []
            bar = next((b for b in bars if live._ts(b['t']) == t), None)
            px = bar and (bar.get('vw') or bar.get('c'))
            if px:
                local = t.astimezone(live.NY)
                return float(px), auction_minutes(api, local.date()).get(local.time(), BENCH_FILL_MINUTE)
        except Exception:
            pass
    return fallback, (BENCH_FALLBACK if fallback else None)


def _still_held(api, journal: dict, idea: dict, remaining: float) -> bool:
    """Does the account still hold an exiting idea's unsold shares beyond what the other sleeves want?"""
    sign = 1 if idea['side'] == 'long' else -1
    try:
        held = next((live._signed_qty(p) for p in api.get('/v2/positions') if p['symbol'] == idea['symbol']), 0.0)
    except Exception:
        return True  # unknown: do not book an exit we cannot confirm
    others = live.net_shares(journal).get(idea['symbol'], 0)  # the AI sleeve's target already excludes exiting ideas
    return sign * (held - others) >= remaining - 1e-6


def _ai_wait(idea: dict) -> tuple[str, str]:
    """(since when, order side) of the fills an idea is waiting for: its entry, or its exit."""
    buy = (idea['side'] == 'long') == (idea['status'] == 'pending')
    return (idea['booked_at'] if idea['status'] == 'pending' else idea['exit_signal_at']), ('buy' if buy else 'sell')


def allocate_fills(waiting: dict[str, dict], orders: list[dict]) -> dict[str, dict]:
    """Attribute the bot's Alpaca fills to the AI ideas waiting for them (an entry or an exit).

    An order counts for an idea when it is one of the bot's (client id ``lab-``), for the idea's
    symbol, on the side the idea needs, and submitted after the idea was booked (or its exit signalled).
    Account orders are net across sleeves, so each order's filled quantity is shared out, in order of
    submission, in proportion to each waiting idea's remaining need, each idea getting
    ``filled x need / max(order qty, total need)``. When other sleeves traded the same way the order is
    larger than the ideas' need and a filled order gives each idea exactly its need; when another
    sleeve's opposite trade netted part of it away, the ideas split what was actually filled pro rata,
    and the netted part is never counted as filled. Returns {key: filled, value (qty x price), working
    (a matching order is still open), last (latest fill time)}."""
    out: dict[str, dict[str, Any]] = {k: {'filled': 0.0, 'value': 0.0, 'working': False, 'last': None} for k in waiting}
    for o in sorted(orders, key=lambda o: live._ts(o['submitted_at'])):
        at = live._ts(o['submitted_at'])
        mine = [k for k, i in waiting.items() if i['symbol'] == o['symbol'] and _ai_wait(i)[1] == o.get('side')
                and live._ts(_ai_wait(i)[0]) <= at]
        if not mine:
            continue
        if o.get('status') not in live.DONE_ORDER:
            for k in mine:
                out[k]['working'] = True
        filled, price = float(o.get('filled_qty') or 0), float(o.get('filled_avg_price') or 0)
        need = {k: waiting[k]['shares'] - out[k]['filled'] for k in mine}
        total = sum(v for v in need.values() if v > 0)
        if filled <= 0 or price <= 0 or total <= 1e-9:
            continue
        denom = max(float(o.get('qty') or filled), total)
        for k, n in need.items():
            q = min(max(n, 0.0), filled * max(n, 0.0) / denom)
            if q > 0:
                out[k]['filled'] += q
                out[k]['value'] += q * price
                out[k]['last'] = max(out[k]['last'] or '', str(o.get('filled_at') or o['submitted_at']))
    return out


def _bot_orders(api, waiting: dict[str, dict]) -> list[dict]:
    since = min(live._ts(_ai_wait(i)[0]) for i in waiting.values()) - timedelta(seconds=1)
    q = urllib.parse.urlencode({'status': 'all', 'after': since.isoformat(), 'direction': 'asc', 'limit': 500, 'nested': 'false',
                                'symbols': ','.join(sorted({i['symbol'] for i in waiting.values()}))})
    return [o for o in api.get(f'/v2/orders?{q}') or [] if (o.get('client_order_id') or '').startswith('lab-')]


def _ai_close(book: dict, idea: dict) -> None:
    """Move an idea to the closed list. The list keeps the last 300 ideas; the net P&L of fill-priced ones
    that drop off is carried in ``realized_before``, so the kill rule never forgets it."""
    closed = book['closed'] + [idea]
    gone = sum(c.get('pnl') or 0 for c in closed[:-300] if c.get('status') == 'closed')
    book['realized_before'] = round(book.get('realized_before', 0.0) + gone, 2)
    book['closed'] = closed[-300:]


def _last_mark(idea: dict) -> dict:
    """The last price known for a held idea when a run reads none for it (#3481): its last snapshot mark (every pass that
    reads a price for it stores one: ``refresh_ai_sleeve`` and ``ai_stop_exits``), else the trade that signalled its exit,
    else its entry fill. ``{mark, mark_at, basis}``. The kill rule values the idea at it, as the
    fill NAV keeps its last marks on a day with no mark, so a missing price neither hides a loss nor invents one."""
    if idea.get('mark'):
        return {'mark': idea['mark'], 'mark_at': idea.get('mark_at'), 'basis': 'last mark'}
    if idea.get('exit_trigger_price'):
        return {'mark': idea['exit_trigger_price'], 'mark_at': idea.get('exit_signal_at'), 'basis': 'exit trigger'}
    return {'mark': idea['entry_price'], 'mark_at': idea.get('entered_at'), 'basis': 'entry fill'}


def marks_behind(ideas: dict, now: datetime) -> dict:
    """Held AI ideas (open or exiting) whose last known mark (``_last_mark``) is more than one session old: taken on a
    New York day before the last completed session (``pretrade.last_completed_session``), so a whole session passed with
    no price for it and its stop and the kill rule's value rest on that mark. ``{symbol: {mark, mark_at, basis}}``; a
    mark with no time counts as behind. Reported only: no stop or kill is decided on it (#3482)."""
    last = pretrade.last_completed_session(now)
    behind = {}
    for i in ideas.values():
        if i.get('status') in ('open', 'exiting') and i.get('entry_price'):
            m = _last_mark(i)
            if not m.get('mark_at') or live._ts(m['mark_at']).astimezone(live.NY).date() < last:
                behind[i['symbol']] = m
    return behind


def _behind(ideas: dict, now: datetime) -> dict:
    """``marks_behind`` as result keys, in its own guarded block: reporting only, so a raise (an unreadable mark time) is
    logged and named in ``marks_behind_error`` and never costs a run the stops it fired or their orders (#3524 review)."""
    try:
        behind = marks_behind(ideas, now)
    except Exception as e:
        log.exception('AI-ideas marks_behind failed')
        return {'marks_behind_error': f'{type(e).__name__}: {e}'[:160]}
    return {'marks_behind': behind} if behind else {}


def current_prints(snaps: dict, symbols, now: datetime) -> tuple[dict, dict, dict]:
    """Each symbol's last trade from Alpaca stock snapshots, split by ``pretrade.print_current``: ``(price, at, stale)``,
    ``price`` and ``at`` (its print time, isoformat) for the current ones only, ``stale`` ``{symbol: {p, t}}`` for a print
    taken before the newest session that has opened (or with no readable time). A stale print decides no target or
    horizon exit, no size and no kill-rule value (the idea keeps ``_last_mark``); it is reported (#3540), and it fires
    only a stop it is already at or through (``stale_stop``, #3545)."""
    price, at, stale = {}, {}, {}
    for s in symbols:
        t = (snaps.get(s) or {}).get('latestTrade') or {}
        if not t.get('p'):
            continue
        stamp = pretrade._stamp(t.get('t'))
        if stamp and pretrade.print_current(t['t'], now):
            price[s], at[s] = t['p'], stamp.isoformat()
        else:
            stale[s] = {'p': t['p'], 't': t.get('t')}
    return price, at, stale


def _move_pct(idea: dict, px: float) -> float:
    """The idea's move from its entry fill to ``px``, in percent, signed so that a loss is negative on either side."""
    return (1 if idea['side'] == 'long' else -1) * (px / idea['entry_price'] - 1) * 100


def stale_stop(idea: dict, stale: dict) -> float | None:
    """The move (``_move_pct``) of a stale print (``current_prints``) that is already at or through the idea's stop (a
    long's print at or below its stop price, a short's at or above it), else None. Such a print fires the stop: an exit
    only reduces risk, so an after-hours print through the stop does not wait for the day's first current print (#3545).
    The trade-off: the name may have recovered since that print, and the exit then sells (or covers) a position that is
    back inside its stop. A stale print inside the stop decides nothing."""
    if not stale.get('p'):
        return None
    move = _move_pct(idea, stale['p'])
    return move if move <= -idea['stop_pct'] else None


def refresh_ai_sleeve(api, journal: dict, equity: float, now: datetime, fence: dict | None = None) -> dict:
    """Turn the desk analyst's Alpaca ideas into the AI-ideas sleeve's share targets, and keep each
    idea's forward record from the account's real fills.

    An idea goes ``pending`` -> ``open`` -> ``exiting`` -> closed. A new idea is booked ``pending`` (its
    shares join the sleeve's target, so the open session or the reconciler sends the order) and becomes
    ``open`` only when fills of the bot's own orders sent after the booking confirm the position change
    (``allocate_fills``); its entry price is the volume-weighted fill price. If nothing fills by the end
    of the booking day (order error, execute off, short refused, netted away), it is dropped as
    ``not filled`` and never counts in P&L; a partial fill at the day's end opens the filled shares.
    An open idea whose stop or target is touched (last trade, checked every reconcile, ~5 min) or whose
    horizon passes becomes ``exiting``: it leaves the target, and it closes at the fill price of the
    bot's orders that implement the exit. If an exit is still unfilled when its day ends (e.g. netted
    against another sleeve's buy), the rest is closed at the last trade and flagged (``exit_basis``).
    P&L is charged the backtests' stressed costs (``ai_idea_pnl``); gross is kept too.

    Ideas are keyed by their id, so a repost of an open idea extends it (new stop/target/horizon from
    now) instead of stacking a second position, within AI_MAX_LIFE: the stop never widens beyond the first post's,
    and the horizon never runs past AI_MAX_LIFE first horizons from entry (``repost_capped`` says what was held). A fresh idea on the other side of a
    name that has a live idea is passed over (``opposite_side_open``), never flipped. Fresh ideas that no rule holds are sized by conviction from the budget
    that live ideas leave (a held idea takes no share of it), so the sleeve's gross never exceeds AI_ALLOCATION of equity (and one idea
    at most AI_MAX_IDEA_SHARE of it). After an AI_KILL_DRAWDOWN net loss on closed plus open ideas
    the sleeve stops opening ideas and stays stopped until ``journal['ai_ideas']['killed']`` is cleared by hand. An open
    idea is valued at this run's last trade (kept on it as ``mark``, ``mark_at`` its print time) when the print is current
    (``current_prints``); one with no current print this run at its last known mark (``_last_mark``), named in
    ``stale_marks`` (with ``stale_print`` when the snapshot had an old one). A stale print sizes nothing and fires only a
    stop it is already through (``stale_stop``: the idea keeps the print as ``exit_stale_print``, ``stale_stops`` names
    it). The spare room for fresh ideas values a held idea at its current print, else its last known mark (``_last_mark``).

    While the restore ``fence`` stands (#373) no fresh idea is booked (``fenced`` lists them); a post that is still
    fresh when the fence clears is booked then. Fills, exits and the kill rule run as without it."""
    if safety.staging():  # STAGING=1: the analyst's ideas are not booked into targets (no AI-ideas order)
        return safety.skipped('live.refresh_ai_sleeve')
    from lab.analyst import documents as analyst
    book = journal.setdefault('ai_ideas', {'ideas': {}, 'closed': []})
    doc = analyst.load('ideas', max_age_hours=36) or {'items': []}
    doc_at = doc.get('at', '')
    posted = {i['id']: {**i, 'vetoed': True} for i in doc.get('vetoed') or []
              if isinstance(i, dict) and i.get('venue') == 'alpaca' and i.get('id')}
    posted.update({i['id']: i for i in doc['items'] if i['venue'] == 'alpaca'})  # an approved idea wins over a veto
    ideas = book['ideas']
    for key in [k for k in ideas if live.LEGACY_IDEA_KEY.match(k)]:  # older records were keyed "<post date>:<id>"
        idea = ideas.pop(key)
        if doc_at[:10] == key[:10]:
            idea.setdefault('doc_at', doc_at)  # entered from this very post: it is not a repost of itself
        ideas.setdefault(key[11:], idea)
    for idea in ideas.values():  # records priced from snapshots: confirm them from the account's fills
        if 'status' not in idea:
            idea.update(status='pending', booked_at=idea.pop('entered_at'), quote_price=idea.pop('entry_price'))
    for c in book['closed']:
        c.setdefault('status', 'snapshot-priced (before fills; not in the record)')
    symbols = sorted({i['symbol'] for i in list(posted.values()) + list(ideas.values())} | ({live.AI_BENCHMARK} if posted or ideas else set()))
    if symbols:  # the analyst's vetoed Alpaca ideas ride the same snapshot, for the veto record's reference only
        symbols = sorted(set(symbols) | {i['symbol'] for i in doc.get('vetoed') or []
                                          if isinstance(i, dict) and i.get('venue') == 'alpaca' and i.get('symbol')})
    snaps = api.snapshots(symbols) if symbols else {}
    price, printed_at, stale_prints = current_prints(snaps, symbols, now)
    for key, idea in ideas.items():  # a repost of the same id and side extends the idea
        new = posted.get(key)
        if (new and idea['status'] != 'exiting' and new['symbol'] == idea['symbol'] and new['side'] == idea['side']
                and idea.get('doc_at') != doc_at):
            if new.get('vetoed') and not idea.get('vetoed'):
                # A veto of an approved open idea does not extend it (it runs out on its own stop, target or horizon);
                # the post is still marked used, so it cannot book the idea again once it closes.
                idea['doc_at'] = doc_at
                continue
            first = idea.setdefault('first_post', {'stop_pct': idea['stop_pct'], 'horizon_days': idea['horizon_days']})
            start = live._ts(idea.get('entered_at') or idea['booked_at'])
            life = live.AI_MAX_LIFE * first['horizon_days']
            capped = [f'stop {new["stop_pct"]:g}% kept at {first["stop_pct"]:g}%'] if new['stop_pct'] > first['stop_pct'] else []
            horizon = {'horizon_from': now.isoformat(), 'horizon_days': new['horizon_days']}
            if now + timedelta(days=new['horizon_days']) > start + timedelta(days=life):
                horizon = {'horizon_from': start.isoformat(), 'horizon_days': life}
                capped.append(f'horizon ends {life:g} days after entry')
            idea.update({k: new[k] for k in ('target_pct', 'thesis', 'sources', 'conviction')}, **horizon,
                        stop_pct=min(new['stop_pct'], first['stop_pct']), doc_at=doc_at)
            idea.pop('repost_capped', None)
            if capped:
                idea['repost_capped'] = '; '.join(capped)

    # 1. Fills: confirm entries and exits from the bot's own orders.
    waiting = {k: i for k, i in ideas.items() if i['status'] in ('pending', 'exiting')}
    progress = allocate_fills(waiting, _bot_orders(api, waiting)) if waiting else {}
    today = now.astimezone(live.NY).date()
    confirmed, not_filled, closed_now, exits_now = [], [], [], []
    for key, p in progress.items():
        idea = ideas[key]
        since = _ai_wait(idea)[0]
        if p['filled'] < idea['shares'] - 1e-6 and (p['working'] or live._ts(since).astimezone(live.NY).date() >= today):
            idea['filled_so_far'] = round(p['filled'], 4)  # still working, or the day is not over
            continue
        idea.pop('filled_so_far', None)
        if idea['status'] == 'pending':
            shares = int(p['filled'] + 1e-6)
            if shares < 1:
                idea.update(status='not filled', dropped_at=now.isoformat(),
                            reason='no fill of the bot’s orders by the end of the booking day')
                _ai_close(book, idea)
                not_filled.append(key)
                del ideas[key]
                continue
            bench, bench_basis = bench_at(api, p['last'], price.get(live.AI_BENCHMARK))
            idea.update(status='open', requested_shares=idea['shares'], shares=shares, entry_price=round(p['value'] / p['filled'], 4),
                        entered_at=live._ts(p['last'] or now).isoformat(), entry_basis='fills', bench_entry=bench,
                        bench_basis={'entry': bench_basis})
            confirmed.append(key)
        else:
            filled = min(p['filled'], idea['shares'])
            if filled < idea['shares'] - 1e-6 and _still_held(api, journal, idea, idea['shares'] - filled):
                # The day ended without the exit filling and the account still holds the shares: keep the
                # idea exiting (off the target, so the reconciler keeps selling) instead of booking an exit
                # the account never made.
                idea['exit_waiting'] = f'{idea["shares"] - filled:g} shares still held at {now.isoformat(timespec="minutes")}'
                idea.setdefault('exit_waiting_since', now.isoformat())
                continue
            mark = price.get(idea['symbol']) or idea['exit_trigger_price']
            exit_price = (p['value'] + (idea['shares'] - filled) * mark) / idea['shares']
            basis = 'fills' if filled >= idea['shares'] - 1e-6 else 'fills+last trade' if filled else 'last trade (no fill)'
            at = live._ts(p['last']).isoformat() if p['last'] and basis == 'fills' else now.isoformat()
            bench, bench_basis = bench_at(api, at if basis == 'fills' else None, price.get(live.AI_BENCHMARK))
            # Only an exit priced from fills belongs in the record (P&L, alpha, kill rule); shares that left
            # the account some other way (a manual or untagged sale) are 'exit unpriced': shown, not counted.
            idea.update(status='closed' if basis == 'fills' else 'exit unpriced', exit_price=round(exit_price, 4), exited_at=at,
                        exit_basis=basis, bench_exit=bench, bench_basis={**(idea.get('bench_basis') or {}), 'exit': bench_basis},
                        **ai_idea_pnl(idea, exit_price, at, bench))
            idea.pop('exit_waiting', None)
            _ai_close(book, idea)
            closed_now.append(idea)
            del ideas[key]

    # 2. Exit signals on open ideas (their P&L is relative to the entry fill price). The analyst's own later
    # review can close its idea ("exit" verdict posted after the entry): the sleeve is its judgment, so it
    # may change its mind; strategy sleeves never follow reviews. Only a review aimed at the idea itself counts
    # (``ai_exit_call``): an exit review of a strategy position in the same symbol (SPY held by a trend
    # sleeve) must not close an AI idea.
    reviews = analyst.load('reviews', max_age_hours=12) or {}
    # The ideas open before this pass, for the ignored-exit count taken after it (a review is judged against the
    # ideas it could have closed, even when a stop or another review moves one of them to exiting in this pass).
    open_before = {k: dict(i) for k, i in ideas.items() if i.get('status') == 'open'}
    stale_stops = {}
    for key, idea in ideas.items():
        if idea['status'] != 'open':
            continue
        px = price.get(idea['symbol'])
        if not px:  # no current print: only a stale one already through the stop fires (#3545)
            stale = stale_prints.get(idea['symbol']) or {}
            if (move := stale_stop(idea, stale)) is not None:
                idea.update(status='exiting', exit_signal_at=now.isoformat(), exit_reason='stop', exit_trigger_price=stale['p'],
                            exit_trigger_move_pct=round(move, 3), exit_stale_print=stale)
                exits_now.append(idea['symbol'])
                stale_stops[idea['symbol']] = stale
            continue
        move = _move_pct(idea, px)
        age = (now - live._ts(idea.get('horizon_from') or idea['entered_at'])).days
        call = ai_exit_call(reviews, key, idea)
        reason = ('stop' if move <= -idea['stop_pct'] else 'target' if idea.get('target_pct') and move >= idea['target_pct']
                  else 'horizon' if age >= idea['horizon_days']
                  else 'analyst exit' if call and reviews and reviews.get('at', '') > idea['entered_at'] else None)
        if reason == 'analyst exit':
            idea['exit_why'] = call.get('why') if call else None
        if reason:
            idea.update(status='exiting', exit_signal_at=now.isoformat(), exit_reason=reason, exit_trigger_price=px,
                        exit_trigger_move_pct=round(move, 3))
            exits_now.append(idea['symbol'])
    # Reporting only, after the exits and guarded: a failure here is logged and never costs a run its stops.
    try:
        ignored_exits, ignored_error = _count_ignored_exits(book, reviews, open_before)['n'], None
    except Exception as e:
        log.exception('AI-ideas ignored-exit count failed')
        ignored_exits, ignored_error = None, f'{type(e).__name__}: {e}'[:160]

    # 3. The record (fills only, net of stressed costs) and the kill rule. The closed list keeps the last 300
    # ideas; the net P&L of older ones is carried in realized_before, so the kill rule never forgets it.
    record = [c for c in book['closed'] if c.get('status') == 'closed']
    realized = book.get('realized_before', 0.0) + sum(c['pnl'] for c in record)
    held = [i for i in ideas.values() if i['status'] in ('open', 'exiting')]
    stale_marks = {}
    for i in held:
        if price.get(i['symbol']):
            i.update(mark=price[i['symbol']], mark_at=printed_at[i['symbol']])
        else:
            stale_marks[i['symbol']] = {**_last_mark(i), **({'stale_print': stale_prints[i['symbol']]}
                                                             if i['symbol'] in stale_prints else {})}
    if stale_marks:
        log.warning('AI-ideas kill rule valued on last known marks, no price this run: %s', stale_marks)
    unrealized = sum(ai_idea_pnl(i, price.get(i['symbol']) or _last_mark(i)['mark'], now.isoformat())['pnl'] for i in held)
    budget = equity * live.AI_ALLOCATION
    if not book.get('killed') and budget > 0 and (realized + unrealized) / budget <= live.AI_KILL_DRAWDOWN:
        book['killed'] = now.isoformat()  # latched: a bounce does not re-arm the sleeve

    # 4. Fresh ideas, booked pending. ``passed`` notes the fresh ideas a rule passed over, for the veto record only.
    booked, skipped, passed, fenced = [], {}, {}, []
    borrow: dict[str, Any] = {}
    # A closed idea re-enters only when reposted later (legacy records carry the post date in their key).
    done = {(c.get('id'), c.get('doc_at') or str(c.get('key') or '')[:10]) for c in book['closed']}
    fresh = {k: i for k, i in posted.items() if k not in ideas and (k, doc_at) not in done and (k, doc_at[:10]) not in done}
    if book.get('killed'):
        passed = dict.fromkeys(fresh, 'sleeve_killed')
    elif fence:  # the restore fence: nothing new is booked (not a veto: the idea is booked if still posted afterwards)
        fenced = sorted(fresh)
    else:
        # A held idea at its current print, else its last known mark (#3545: a stale name was valued at its entry fill).
        used = sum((price.get(i['symbol']) or (_last_mark(i)['mark'] if i.get('entry_price') else i['quote_price'])) * i['shares']
                   for i in ideas.values())
        room = max(0.0, budget - used)
        sizable: dict[str, float] = {}  # the fresh ideas no rule holds, with their price: only these share the conviction total (#1998)
        for key, i in fresh.items():
            # One side per symbol across posts (#1986; desk_ideas.post refuses it within one post): a fresh idea
            # against a live (pending, open or exiting) idea in the same name is passed over, never close-and-flip.
            against = next((k for k, x in ideas.items() if x['symbol'] == i['symbol'] and x['side'] != i['side']), None)
            first = next((k for k in sizable if fresh[k]['symbol'] == i['symbol'] and fresh[k]['side'] != i['side']), None)
            if against or first:
                skipped[key] = (f"opposite side: {ideas[against]['side']} {against} is {ideas[against]['status']} in {i['symbol']}"
                                if against else f"opposite side: {fresh[first]['side']} {first} is booked first in {i['symbol']}")
                passed[key] = 'opposite_side_open'
                continue
            px = price.get(i['symbol'])
            if not px:
                passed[key] = 'no_price'
                continue
            # The pre-trade checks (lab/trading/pretrade.py): a price the snapshot's own quote and daily bar contradict (NOW,
            # 130.00 against 143.46 / 156.45 on 2026-10-28) is not booked, nor a short under SEC Rule 201. An unknown
            # (no fresh two-sided quote) holds every idea (#2005, #3540): nothing confirms the price it would be sized
            # on now, whatever its quote was when it was posted. A held idea stays posted and is read again next run.
            check = pretrade.snapshot_check(snaps.get(i['symbol']), now)
            if check['status'] in ('block', 'unknown'):
                skipped[key] = f"price check: {check['reason']}"
                passed[key] = 'price_check'
                continue
            # A name with no completed session behind it (a first-day listing: no ``prevDailyBar`` close) is not
            # booked on either side, whatever list it reached the universe through (#3062); its Rule 201 state is
            # unknown too, so a short whose state cannot be read is held the same way.
            if not pretrade.has_history(snaps.get(i['symbol'])):
                skipped[key] = 'no price history: the snapshot has no prior-session close (a first-day listing)'
                passed[key] = 'no_history'
                continue
            if i['side'] == 'short' and check['ssr'] is None:
                skipped[key] = 'Rule 201 state unknown: no daily bar to read it from, so the short is held'
                passed[key] = 'short_restricted'
                continue
            if i['side'] == 'short' and check['ssr']:
                skipped[key] = 'Rule 201: down 10% or more from the prior close, shorts restricted today and next session'
                passed[key] = 'short_restricted'
                continue
            if i['side'] == 'short' and (why := _ai_short_refused(api, i['symbol'], borrow)):
                skipped[key] = why  # never book a short the account cannot open (the record would show a phantom)
                passed[key] = 'short_refused'
                continue
            sizable[key] = px
        # Sized by conviction over the ideas that can book: a held idea takes no share of the room (#1998).
        weight = {k: fresh[k]['conviction'] * (live.AI_VETO_SIZE if fresh[k].get('vetoed') else 1) for k in sizable}
        total = sum(weight.values())
        for key, px in sizable.items():
            i = fresh[key]
            cap = budget * live.AI_MAX_IDEA_SHARE * (live.AI_VETO_SIZE if i.get('vetoed') else 1)
            shares = int(min(room * weight[key] / total, cap) // px) if total else 0
            if shares < 1:
                passed[key] = 'size_zero'
                continue
            ideas[key] = {**i, 'key': key, 'doc_at': doc_at, 'status': 'pending', 'booked_at': now.isoformat(),
                          'quote_price': px, 'shares': shares}
            booked.append(key)
    sleeve: dict[str, Any] = {'shares': {}, 'tier': 'ai', 'capital': budget, 'updated': now.isoformat()}
    for i in ideas.values():  # pending and open ideas are targeted; exiting ones are being sold
        if i['status'] in ('pending', 'open'):
            sleeve['shares'][i['symbol']] = sleeve['shares'].get(i['symbol'], 0) + i['shares'] * (1 if i['side'] == 'long' else -1)
    journal['sleeves'][live.AI_SLEEVE] = sleeve
    # The veto record (lab.analyst.vetoes), after every target is set and guarded: measurement only, it never books, sizes
    # or blocks an idea, and a failure is logged, never raised into the run.
    try:
        vetoes.note(journal, doc, passed, snaps, now, fetch=api.snapshots)
    except Exception:
        log.exception('vetoes: not recorded this run')
    count = lambda s: sum(i['status'] == s for i in ideas.values())
    return {'open': count('open'), 'pending': count('pending'), 'exiting': sorted({i['symbol'] for i in ideas.values() if i['status'] == 'exiting'}),
            'opened': booked, 'confirmed': confirmed, 'not_filled': not_filled,
            'closed': [(c['symbol'], c['exit_reason'], c['pnl']) for c in closed_now],
            'realized': round(realized, 2), 'gross_realized': round(sum(c.get('gross_pnl', c['pnl']) for c in record), 2),
            'unrealized': round(unrealized, 2), 'trades': len(record), 'killed': bool(book.get('killed')),
            'budget': round(budget, 2), 'exits_now': exits_now, **({'skipped': skipped} if skipped else {}),
            **({'fenced': fenced} if fenced else {}), **({'stale_marks': stale_marks} if stale_marks else {}),
            **({'stale_stops': stale_stops} if stale_stops else {}),
            **_behind(ideas, now),
            'exits_waiting': {i['symbol']: {'since': i['exit_waiting_since'], 'days': round((now - live._ts(i['exit_waiting_since'])).total_seconds() / 86400, 1)}
                              for i in ideas.values() if i.get('exit_waiting_since')},
            'alpha': _alpha_stats(record), 'veto_rate': _veto_rate(doc), 'exit_reviews_ignored': ignored_exits,
            **({'exit_reviews_ignored_error': ignored_error} if ignored_error else {}),
            'priced_from': 'fills of the bot’s orders (VWAP, pro rata when netted), net of stressed costs'}


def ai_stop_exits(api, journal: dict, now: datetime) -> dict:
    """The AI ideas' stops alone (#2399), for the pass from the bell until the open session: an open idea whose last
    trade is through its stop becomes ``exiting`` exactly as ``refresh_ai_sleeve`` marks it, and leaves the sleeve's
    target. Nothing is booked, extended, re-sized or confirmed here (the open session's ``refresh_ai_sleeve`` does
    that, and confirms the exit's fills); targets and horizons wait for it too. ``{exits_now, checked}``: ``checked``
    counts the stops tested. An idea whose snapshot print is stale (from before the newest session that has opened:
    ``current_prints``) but already at or through its stop fires it (``stale_stop``, #3545), named in ``stale_stops``. One
    with no current print otherwise (none, or a stale one inside the stop) is not tested (no stop is decided on an old
    mark) and is named in ``unpriced`` with its last known mark (and ``stale_print``), and logged (#3482, #3540);
    ``marks_behind`` names held
    ideas whose mark is more than one session old (in its own guarded block: it never costs the pass its exits)."""
    if safety.staging():
        return safety.skipped('live.ai_stop_exits')
    book = journal.get('ai_ideas') or {}
    ideas = book.get('ideas') or {}
    live_ideas = {k: i for k, i in ideas.items() if i.get('status') == 'open' and i.get('entry_price')}
    if not live_ideas:
        return {'exits_now': [], 'checked': 0}
    symbols = sorted({i['symbol'] for i in live_ideas.values()})
    price, printed_at, stale_prints = current_prints(api.snapshots(symbols), symbols, now)
    exits_now, unpriced, stale_stops = [], {}, {}
    for idea in live_ideas.values():
        px = price.get(idea['symbol'])
        stale = stale_prints.get(idea['symbol']) or {}
        if not px and (move := stale_stop(idea, stale)) is not None:  # a stale print through the stop fires it (#3545)
            idea.update(status='exiting', exit_signal_at=now.isoformat(), exit_reason='stop', exit_trigger_price=stale['p'],
                        exit_trigger_move_pct=round(move, 3), exit_stale_print=stale)
            exits_now.append(idea['symbol'])
            stale_stops[idea['symbol']] = stale
            continue
        if not px:  # its stop is not tested this pass, and the result says so
            unpriced[idea['symbol']] = {**_last_mark(idea), **({'stale_print': stale} if stale else {})}
            continue
        idea.update(mark=px, mark_at=printed_at[idea['symbol']])  # the newest current print, for ``_last_mark`` (#3481)
        move = _move_pct(idea, px)
        if move <= -idea['stop_pct']:
            idea.update(status='exiting', exit_signal_at=now.isoformat(), exit_reason='stop', exit_trigger_price=px,
                        exit_trigger_move_pct=round(move, 3))
            exits_now.append(idea['symbol'])
    sleeve = journal['sleeves'].get(live.AI_SLEEVE)
    if exits_now and isinstance(sleeve, dict):
        shares: dict[str, int] = {}
        for i in ideas.values():  # as refresh_ai_sleeve targets them: pending and open ideas; exiting ones are sold
            if i['status'] in ('pending', 'open'):
                shares[i['symbol']] = shares.get(i['symbol'], 0) + i['shares'] * (1 if i['side'] == 'long' else -1)
        sleeve.update(shares=shares, updated=now.isoformat())
    if unpriced:
        log.warning('AI-ideas stops not checked, no current last trade this pass: %s', unpriced)
    return {'exits_now': exits_now, 'checked': len(live_ideas) - len(unpriced), **({'unpriced': unpriced} if unpriced else {}),
            **({'stale_stops': stale_stops} if stale_stops else {}),
            **_behind(ideas, now)}


def ai_exit_call(reviews: dict, key: str, idea: dict) -> dict | None:
    """The analyst's ``exit`` review aimed at this AI idea, if any. The review must be an Alpaca review of the
    idea's symbol and name the idea: its ``idea_id`` equals the idea's id, or (without an ``idea_id``) it is
    marked ``sleeve: 'ai-ideas'``. A review with neither field (a strategy position, or a post from before
    the fields existed), one naming another sleeve, or one with another idea's ``idea_id`` never closes it."""
    if not reviews.get('at'):
        return None
    symbol = idea['symbol'].replace('/', '').upper()
    for r in reviews.get('items') or []:
        sleeve = r.get('sleeve')
        if (r.get('verdict') != 'exit' or str(r.get('venue') or '').strip().lower() != 'alpaca'
                or (sleeve is not None and str(sleeve).strip().lower() != live.AI_SLEEVE)
                or str(r.get('symbol') or '').replace('/', '').upper() != symbol):
            continue  # another venue, symbol or book (a review naming a strategy sleeve never closes an AI idea)
        if r.get('idea_id'):
            if r['idea_id'] in (key, idea.get('id')):
                return r
        elif sleeve is not None:  # sleeve 'ai-ideas' (any case), checked above
            return r
    return None


IGNORED_EXITS_KEPT = 20


def ignored_exit_reviews(reviews: dict, ideas: dict) -> list[dict]:
    """Alpaca ``exit`` reviews that closed no AI idea although one was open in the symbol: the symbol is held by
    an idea that was open when the review was posted, the review names no other sleeve, and ``ai_exit_call``
    matches it to none of those ideas, because it carries neither ``sleeve`` nor ``idea_id`` (``no
    sleeve/idea_id``: read as a strategy review, as the playbook says) or its ``idea_id`` names another idea (the
    inbox rejects those, so they appear only when its check was skipped). The terminal counts them so an AI exit
    the analyst forgot to tag is visible."""
    if not reviews.get('at'):
        return []
    held: dict[str, list] = {}
    for key, idea in ideas.items():
        if idea.get('status') == 'open' and reviews['at'] > str(idea.get('entered_at') or ''):
            held.setdefault(idea['symbol'].replace('/', '').upper(), []).append((key, idea))
    out = []
    for r in reviews.get('items') or []:
        sleeve = r.get('sleeve')
        mine = held.get(str(r.get('symbol') or '').replace('/', '').upper())
        if (r.get('verdict') != 'exit' or str(r.get('venue') or '').strip().lower() != 'alpaca' or not mine
                or (sleeve is not None and str(sleeve).strip().lower() != live.AI_SLEEVE)):
            continue
        if any(ai_exit_call({'at': reviews['at'], 'items': [r]}, key, idea) for key, idea in mine):
            continue
        why = f"idea_id {r['idea_id']} is not the open idea" if r.get('idea_id') else 'no sleeve/idea_id'
        out.append({'at': reviews['at'], 'symbol': r.get('symbol'), 'why': why, 'open_ids': sorted(k for k, _ in mine)})
    return out


def _count_ignored_exits(book: dict, reviews: dict, ideas: dict) -> dict:
    """Count each reviews post's ignored exit reviews once, against ``ideas`` (those open before this run's exit
    pass), in ``book['exit_reviews_ignored']``: n, the post last counted, and the newest IGNORED_EXITS_KEPT rows."""
    if not reviews.get('at'):
        return book.get('exit_reviews_ignored') or {'n': 0}
    tally = book.setdefault('exit_reviews_ignored', {'n': 0, 'last_post': None, 'recent': []})
    if reviews['at'] != tally.get('last_post'):
        rows = live.ignored_exit_reviews(reviews, ideas)
        tally.update(n=tally.get('n', 0) + len(rows), last_post=reviews['at'],
                     recent=((tally.get('recent') or []) + rows)[-IGNORED_EXITS_KEPT:])
    return tally


def alpha_basis(idea: dict) -> str:
    """The benchmark basis an idea's alpha rests on: its least comparable leg (``BENCH_ORDER``). A leg without a
    recorded basis was priced before ``bench_at`` existed, from SPY's latest trade, so it counts as that."""
    basis: dict[str, Any] = dict(idea['bench_basis']) if isinstance(idea.get('bench_basis'), dict) else {}
    legs: list[str] = [str(basis[leg]) if str(basis.get(leg)) in BENCH_ORDER else BENCH_FALLBACK for leg in ('entry', 'exit')]
    return max(legs, key=BENCH_ORDER.index)


def _mean_t(a: list[float]) -> dict:
    """Mean (percent per idea), n and a t-stat (from 3 ideas on)."""
    if not a:
        return {'n': 0, 'mean_pct': None, 't': None}
    mean = sum(a) / len(a)
    sd = (sum((x - mean) ** 2 for x in a) / (len(a) - 1)) ** 0.5 if len(a) > 2 else None
    return {'n': len(a), 'mean_pct': round(mean, 3), 't': round(mean / (sd / len(a) ** 0.5), 2) if sd else None}


def _alpha_stats(record: list[dict]) -> dict:
    """Alpha over SPY (percent per idea) of fill-priced closed ideas, never pooled across benchmark bases.

    The headline ``{n, mean_pct, t}`` covers the ideas whose SPY legs both came from a fill-minute bar
    (``basis``); ``by_basis`` gives the same stats for every basis present (auction bars and the ``latest
    trade`` fallback apart, see ``alpha_basis``). ``n_all`` counts every idea with an alpha, ``fallback_share``
    is the share of them on the latest-trade fallback, and ``fallback_review`` turns true once
    FALLBACK_REVIEW_AFTER of them have closed with more than FALLBACK_REVIEW_SHARE on it (time to price SPY
    from SIP or daily open/close bars instead)."""
    groups: dict[str, list[float]] = {}
    for c in record:
        if c.get('alpha_pct') is not None:
            groups.setdefault(alpha_basis(c), []).append(c['alpha_pct'])
    n_all = sum(len(a) for a in groups.values())
    share = round(len(groups.get(BENCH_FALLBACK, [])) / n_all, 3) if n_all else None
    return {**_mean_t(groups.get(BENCH_FILL_MINUTE, [])), 'basis': BENCH_FILL_MINUTE, 'n_all': n_all,
            'by_basis': {b: _mean_t(groups[b]) for b in BENCH_ORDER if b in groups}, 'fallback_share': share,
            'fallback_review': bool(n_all >= FALLBACK_REVIEW_AFTER and share is not None and share > FALLBACK_REVIEW_SHARE)}


def _veto_rate(doc: dict) -> float | None:
    """Share of the latest post's ideas the analyst's own risk check vetoed."""
    n = len(doc.get('items') or []) + len(doc.get('vetoed') or [])
    return round(len(doc.get('vetoed') or []) / n, 3) if n else None


def ai_limits() -> dict:
    """The AI-ideas sleeve's limits, for the terminal (fractions of account equity / of the sleeve)."""
    return {'allocation': live.AI_ALLOCATION, 'max_idea_share': live.AI_MAX_IDEA_SHARE, 'kill_drawdown': live.AI_KILL_DRAWDOWN}


def ai_book_view(book: dict | None, doc: dict | None = None) -> dict | None:
    """The AI-ideas book with its record stats at stable keys: ``alpha`` (``_alpha_stats``: the headline {n,
    mean_pct, t} over fill-priced closed ideas benchmarked on fill-minute bars, ``by_basis`` per benchmark basis,
    ``n_all``, ``fallback_share`` and ``fallback_review``; the same numbers ``refresh_ai_sleeve`` reports),
    ``veto_rate`` (share of the latest post's ideas the analyst's risk check vetoed; None without a post),
    ``veto_n`` (ideas in that post), ``exit_reviews_ignored`` ({n, recent}: exit reviews that closed nothing
    although an open AI idea held the symbol, ``ignored_exit_reviews``) and ``limits``."""
    if not isinstance(book, dict):
        return None
    if doc is None:
        from lab.analyst import documents as analyst
        try:
            doc = analyst.load('ideas', max_age_hours=36) or {}
        except Exception:
            doc = {}
    d_doc: dict[str, Any] = doc if isinstance(doc, dict) else {}
    record = [c for c in book.get('closed') or [] if isinstance(c, dict) and c.get('status') == 'closed']
    tally = book.get('exit_reviews_ignored')
    tally_d: dict[str, Any] = tally if isinstance(tally, dict) else {}
    return {**book, 'alpha': _alpha_stats(record), 'veto_rate': _veto_rate(d_doc),
            'alpha_vetoed': _alpha_stats([c for c in record if c.get('vetoed')]),
            'alpha_approved': _alpha_stats([c for c in record if not c.get('vetoed')]),
            'veto_n': len(d_doc.get('items') or []) + len(d_doc.get('vetoed') or []), 'limits': live.ai_limits(),
            'exit_reviews_ignored': {'n': int(tally_d.get('n') or 0), 'recent': list(tally_d.get('recent') or [])}}


def _ai_short_refused(api, symbol: str, cache: dict) -> str | None:
    """Why a new AI short cannot be booked: its asset record cannot be read, or ``pretrade.short_restriction`` blocks
    it (not shortable, hard to borrow or not marginable at Alpaca), the same rule the post-time check applies
    (``analyst.borrow_checked``, #2005). Checked at every size tier and whatever the account nets to (#1994): a short
    that only trims another sleeve's long today becomes a real borrow when that long exits, and ``check_shorts`` would
    then drop the order while the idea's record showed a short the account never held."""
    if symbol not in cache:
        try:
            cache[symbol] = api.get(f'/v2/assets/{symbol}')
        except Exception as e:
            cache[symbol] = {'error': type(e).__name__}
    asset = cache[symbol] or {}
    if asset.get('error'):
        return f"asset lookup failed ({asset['error']})"
    check = pretrade.short_restriction(1, asset=asset, account={})
    return check.reason if check.status == 'block' else None


from lab.trading import live  # noqa: E402 - bottom import, see the split plan

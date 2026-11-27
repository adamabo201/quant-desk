"""Kalshi simulation: what the scanner signals would do against the real (production) order book.

SIMULATED MONEY. The real account is the Kalshi demo account traded by ``lab.predmarkets.kalshi_trader``;
this book is a research instrument that answers "would these signals make money at real
Kalshi prices and depth?", which the thin demo exchange cannot answer.

Scanner signals are 1-contract shadow bets priced at the top of book. This book turns
them into what a trader would actually do, so the desk shows positions, dollar P&L,
fill rates and slippage instead of per-contract scores:

* sizing: quarter-Kelly on the signal's own probability (the conservative end of an AI
  forecast's band), capped per order, per event (strikes of one event are one bet) and
  in total open risk, on a simulated $1,000 bankroll (about the demo account's size);
* fills: the *production* order book is walked at signal time, taking only levels at or
  better than the signal price, with Kalshi's fee formula per level (every series we
  trade has fee multiplier 1). No level, no fill;
* marks: open positions are marked every cycle at the price we could exit at now
  (YES at the bid, NO at 1 - ask), so unrealized P&L is conservative;
* exits (take-profit and stop-loss in one rule): every cycle each open position is re-valued
  by the model that opened it (crypto fair value from live spot and volatility, the AI
  forecast's point estimate, or the other venue's price). If the market will pay more than
  that value plus fees and a 1c hysteresis, the position is sold into the real bid. When the
  market has moved our way this takes the profit; when the model has turned against us it
  cuts the loss. A fixed stop on a binary contract near expiry would sell at the noisiest
  moment for no expected gain, so there is none;
* settlement: whatever is still held when the market settles pays $1 or $0.

The Kalshi demo exchange lists the same tickers but is nearly empty (2026-09-25: the
busiest of 5,000 open demo markets traded 12 contracts in 24h), so it cannot price these
signals; real orders go there anyway through ``lab.predmarkets.kalshi_trader``.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone

from lab.predmarkets import kalshi_names
from lab.core import activity
from lab.predmarkets.kalshi_account import fee

BANKROLL = float(os.environ.get('KALSHI_SIM_BANKROLL', 1_000))
BOOK_VERSION = '2'  # v1 was a $100k bankroll presented as an account; archived, not deleted
KELLY = 0.25             # fraction of full Kelly
MAX_ORDER = 0.01         # of equity per order
MAX_EVENT = 0.04         # of equity at risk per event
MAX_OPEN = 0.40          # of equity at risk in total
SCANNERS = ('ai_forecast', 'cross_venue', 'event_consensus', 'probability_parity')
# 2026-11-22, owner (simplify step 13, docs/decisions/LEDGER.md): crypto_fair, asset_fair and weather_fair stopped
# scanning and left this list, so none of them can book a simulated or demo order again; news_drift never was on it.
# Their stored signals settle and their scorecards still read (lab/scanners/engine.py). Their records when they stopped:
# crypto_fair -4.1c/contract on the production holdout (event t = -6.25, results/kalshi_crypto_vol.md); asset_fair
# -7.6c/contract forward (t = -2.57, docs/state/2026-09-26.md); weather_fair -4.6c/contract on its holdout (t = -5.4,
# results/kalshi_weather_nws.json). A return is a new pre-registered experiment through the gate (ADR 0026).
# Signals from EARN_FIRST scanners are booked only once their own scorecard is 'promising'
# (>=50 settled events, net > 0, t >= 2). event_consensus (Kalshi games vs Polymarket): the study
# (results/kalshi_polymarket.json) found the two venues equally calibrated on 3,334 matched games and the
# trade-toward-Polymarket rule at -1.5c/contract (202 trades, t=-0.52): not clearly negative, not positive either, so it
# earns its trades. 2026-09-25, user decision: AI probabilities trade on the Kalshi DEMO account now, to build their
# forward record with real orders (the nowcast study and the literature say to expect no edge; the scorecard will tell).
EARN_FIRST = ('event_consensus',)
EXIT_EDGE = 0.01          # hysteresis: sell only when the bid beats model value + fee by this much


def allowed(signal: dict, statuses: dict | None = None) -> bool:
    """May this signal trade (simulation and demo)? Its scanner must be tradeable and not failing, and earn-first
    scanners must be promising."""
    statuses = statuses or {}
    scanner = signal['scanner']
    status = statuses.get(scanner)
    return not (scanner not in SCANNERS or status == 'failing' or (scanner in EARN_FIRST and status != 'promising'))


def schema(con) -> None:
    con.execute('CREATE TABLE IF NOT EXISTS paper_meta(key TEXT PRIMARY KEY, value TEXT)')
    version = con.execute("SELECT value FROM paper_meta WHERE key='version'").fetchone()
    if not version or version[0] != BOOK_VERSION:
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='paper_orders'").fetchone():
            con.execute(f'ALTER TABLE paper_orders RENAME TO paper_orders_archive_v{version[0] if version else 1}')
        con.execute("INSERT OR REPLACE INTO paper_meta VALUES('version', ?)", (BOOK_VERSION,))
    con.execute('''CREATE TABLE IF NOT EXISTS paper_orders(id TEXT PRIMARY KEY, signal_id TEXT UNIQUE, scanner TEXT,
        market TEXT, event TEXT, side TEXT, created_at TEXT, close_at TEXT, limit_price REAL, contracts INTEGER,
        avg_price REAL, fee REAL, cost REAL, levels TEXT, status TEXT, reason TEXT, resolved_at TEXT, outcome REAL, pnl REAL)''')
    con.execute('CREATE TABLE IF NOT EXISTS paper_marks(market TEXT PRIMARY KEY, at TEXT, yes_bid REAL, yes_ask REAL, status TEXT)')
    con.execute('CREATE TABLE IF NOT EXISTS paper_fair(market TEXT, source TEXT, at TEXT, p_yes REAL, PRIMARY KEY(market, source))')
    cols = {r[1] for r in con.execute('PRAGMA table_info(paper_orders)')}
    for col, kind in (('exit_price', 'REAL'),
                      ('exit_fee', 'REAL'), ('exit_reason', 'TEXT')):
        if col not in cols:
            con.execute(f'ALTER TABLE paper_orders ADD COLUMN {col} {kind}')


def event_of(market: str) -> str:
    return market.rsplit('-', 1)[0]


def side_probability(signal: dict) -> float:
    """Probability the bought side wins, as the signal's model sees it. AI forecasts are
    sized on the edge of their band nearest the market, not the point estimate."""
    meta = signal['meta'] if isinstance(signal['meta'], dict) else json.loads(signal['meta'] or '{}')
    p = signal['model_p']
    if signal['scanner'] == 'ai_forecast' and meta.get('band'):
        lo, hi = meta['band']
        return lo if signal['side'] == 'yes' else 1 - hi
    return p if signal['side'] == 'yes' else 1 - p


def asks(book: dict, side: str) -> list[tuple[float, float]]:
    """Prices at which `side` can be bought now, best first. Buying YES lifts NO bids
    (YES price = 1 - NO bid) and vice versa."""
    other = book.get('no_dollars' if side == 'yes' else 'yes_dollars') or []
    return sorted(((round(1 - float(p), 4), float(q)) for p, q in other), key=lambda x: x[0])


def kelly_fraction(p: float, price: float) -> float:
    return max(0.0, (p - price) / (1 - price)) if price < 1 else 0.0


def exit_price(side: str, yes_bid: float | None, yes_ask: float | None) -> float | None:
    """What an open position could be sold for now: YES at the bid, NO at 1 - YES ask."""
    if side == 'yes':
        return yes_bid
    return None if yes_ask is None else round(1 - yes_ask, 4)


def equity(con) -> dict:
    realized = con.execute("SELECT COALESCE(SUM(pnl),0) FROM paper_orders WHERE resolved_at IS NOT NULL").fetchone()[0]
    at_risk = con.execute("SELECT COALESCE(SUM(cost+fee),0) FROM paper_orders WHERE resolved_at IS NULL AND contracts>0").fetchone()[0]
    return {'equity': BANKROLL + realized, 'realized': realized, 'at_risk': at_risk}


def fill(signal: dict, book: dict, budget: float) -> dict:
    """Walk the book up to the signal price, spending at most `budget` dollars incl. fees."""
    p, taken, spent, fees = side_probability(signal), [], 0.0, 0.0
    for price, qty in asks(book, signal['side']):
        if price > signal['price'] + 1e-9 or p - price - fee(price) <= 0:
            break
        per = price + fee(price)
        n = int(min(qty, (budget - spent - fees) // per))
        if n <= 0:
            break
        taken.append((price, n))
        spent += price * n
        fees += fee(price, n)
    n = sum(q for _, q in taken)
    return {'contracts': n, 'avg_price': spent / n if n else None, 'cost': spent, 'fee': fees, 'levels': taken}


def trade(con, signals: list[dict], book_of, statuses: dict | None = None, now: str | None = None) -> list[dict]:
    """Size and fill new signals. `book_of(ticker)` returns the production orderbook."""
    schema(con)
    now = now or datetime.now(timezone.utc).isoformat(timespec='seconds')
    out = []
    for s in signals:
        if not allowed(s, statuses):
            continue
        acct = equity(con)
        eq, event = acct['equity'], event_of(s['market'])
        in_event = con.execute("SELECT COALESCE(SUM(cost+fee),0) FROM paper_orders WHERE event=? AND resolved_at IS NULL",
                               (event,)).fetchone()[0]
        wanted = min(eq * KELLY * kelly_fraction(side_probability(s), s['price']), eq * MAX_ORDER)
        budget = min(wanted, eq * MAX_EVENT - in_event, eq * MAX_OPEN - acct['at_risk'])
        one = s['price'] + fee(s['price'])
        reason, result = None, {'contracts': 0, 'avg_price': None, 'cost': 0.0, 'fee': 0.0, 'levels': []}
        if budget < one:
            reason = 'edge too small to size' if wanted < one else 'risk limit reached'
        else:
            try:
                result = fill(s, book_of(s['market']), budget)
                reason = None if result['contracts'] else 'book moved past the signal price'
            except Exception as e:
                reason = f'orderbook unavailable: {type(e).__name__}'
        n = result['contracts']
        row = {'id': str(uuid.uuid4()), 'signal_id': s['id'], 'scanner': s['scanner'], 'market': s['market'], 'event': event,
               'side': s['side'], 'created_at': now, 'close_at': s['close_at'], 'limit_price': s['price'], 'contracts': n,
               'avg_price': result['avg_price'], 'fee': round(result['fee'], 4), 'cost': round(result['cost'], 4),
               'levels': json.dumps(result['levels']), 'status': 'filled' if n else 'no_fill', 'reason': reason}
        con.execute('INSERT OR IGNORE INTO paper_orders(id,signal_id,scanner,market,event,side,created_at,close_at,limit_price,'
                    'contracts,avg_price,fee,cost,levels,status,reason) VALUES(:id,:signal_id,:scanner,:market,:event,:side,'
                    ':created_at,:close_at,:limit_price,:contracts,:avg_price,:fee,:cost,:levels,:status,:reason)', row)
        out.append(row)
    return out


def set_fair(con, market: str, source: str, p_yes: float, now: str | None = None) -> None:
    """Latest model probability of YES for a market, per signal source (scanners call this)."""
    now = now or datetime.now(timezone.utc).isoformat(timespec='seconds')
    con.execute('INSERT INTO paper_fair(market,source,at,p_yes) VALUES(?,?,?,?) ON CONFLICT(market,source) DO UPDATE SET '
                'at=excluded.at, p_yes=excluded.p_yes', (market, source, now, p_yes))


def open_markets(con) -> set[str]:
    schema(con)
    return {r[0] for r in con.execute('SELECT DISTINCT market FROM paper_orders WHERE resolved_at IS NULL AND contracts>0')}


def fair_value(con, market: str, side: str, scanners: list[str]) -> float | None:
    """Model value of one contract of `side`, averaged over the sources that opened the position."""
    rows = [r[0] for r in con.execute(f"SELECT p_yes FROM paper_fair WHERE market=? AND source IN ({','.join('?' * len(scanners))})",
                                      (market, *scanners))]
    if not rows:
        return None
    p = sum(rows) / len(rows)
    return p if side == 'yes' else 1 - p


def bids(book: dict, side: str) -> list[tuple[float, float]]:
    """Prices at which `side` can be sold now, best first (YES sells into YES bids)."""
    own = book.get('yes_dollars' if side == 'yes' else 'no_dollars') or []
    return sorted(((float(p), float(q)) for p, q in own), key=lambda x: -x[0])


def exits(con, book_of, now: str | None = None) -> list[dict]:
    """Sell every open position whose market now pays more than the model's value of it."""
    now = now or datetime.now(timezone.utc).isoformat(timespec='seconds')
    out = []
    seen_books: dict[str, dict] = {}
    for pos in positions(con):
        fair = pos['fair']
        if fair is None or pos['mark'] is None or pos['mark'] - fee(pos['mark']) < fair + EXIT_EDGE:
            continue  # the quick check on the marked quote; the real book decides below
        try:
            mkt = pos['market']
            if mkt not in seen_books:
                seen_books[mkt] = book_of(mkt)
            levels = bids(seen_books[mkt], pos['side'])
        except Exception:
            continue
        need, got, fees = pos['contracts'], [], 0.0
        for price, qty in levels:
            if price - fee(price) < fair + EXIT_EDGE or need <= 0:
                break
            n = int(min(qty, need))
            got.append((price, n))
            fees += fee(price, n)
            need -= n
        if need > 0:
            continue  # not enough depth above model value to exit the whole position this cycle
        vwap = sum(p * q for p, q in got) / pos['contracts']
        reason = 'take profit' if vwap > pos['avg_price'] else 'model turned against us'
        rows = con.execute('SELECT id, contracts, cost, fee FROM paper_orders WHERE market=? AND side=? AND resolved_at IS NULL '
                           'AND contracts>0', (pos['market'], pos['side'])).fetchall()
        for r in rows:
            share = r['contracts'] / pos['contracts']
            pnl = r['contracts'] * vwap - r['cost'] - r['fee'] - fees * share
            con.execute('UPDATE paper_orders SET resolved_at=?, pnl=?, exit_price=?, exit_fee=?, exit_reason=? WHERE id=?',
                        (now, pnl, vwap, fees * share, reason, r['id']))
        pnl = pos['contracts'] * vwap - pos['cost'] - fees
        out.append({'market': pos['market'], 'side': pos['side'], 'contracts': pos['contracts'], 'price': vwap,
                    'fair': fair, 'pnl': pnl, 'reason': reason})
    return out


def mark(con, get_market, now: str | None = None) -> int:
    """Refresh the exit quote of every market with an open position."""
    schema(con)
    now = now or datetime.now(timezone.utc).isoformat(timespec='seconds')
    markets = [r[0] for r in con.execute('SELECT DISTINCT market FROM paper_orders WHERE resolved_at IS NULL AND contracts>0')]
    done = 0
    seen: dict[str, dict] = {}
    for t in markets:
        try:
            if t not in seen:
                seen[t] = get_market(t)
            m = seen[t]
        except Exception:
            continue
        bid, ask = float(m.get('yes_bid_dollars') or 0), float(m.get('yes_ask_dollars') or 0)
        con.execute('INSERT INTO paper_marks(market,at,yes_bid,yes_ask,status) VALUES(?,?,?,?,?) ON CONFLICT(market) DO UPDATE SET '
                    'at=excluded.at, yes_bid=excluded.yes_bid, yes_ask=excluded.yes_ask, status=excluded.status',
                    (t, now, bid, ask or None, m.get('status')))
        done += 1
    return done


def positions(con) -> list[dict]:
    """Open positions by market and side, marked at the current exit price."""
    schema(con)
    rows = con.execute('''SELECT p.market, p.side, GROUP_CONCAT(DISTINCT p.scanner) scanners, SUM(p.contracts) contracts,
        SUM(p.cost) cost, SUM(p.fee) fee, MIN(p.created_at) opened_at, MAX(p.close_at) close_at,
        m.yes_bid, m.yes_ask, m.at mark_at
        FROM paper_orders p LEFT JOIN paper_marks m ON m.market=p.market
        WHERE p.resolved_at IS NULL AND p.contracts>0 GROUP BY p.market, p.side ORDER BY opened_at''').fetchall()
    out = []
    for r in rows:
        px = exit_price(r['side'], r['yes_bid'], r['yes_ask'])
        value = r['contracts'] * px if px is not None else None
        basis = r['cost'] + r['fee']
        scanners = (r['scanners'] or '').split(',')
        fair = fair_value(con, r['market'], r['side'], scanners)
        tp = next((c / 100 for c in range(1, 100) if c / 100 - fee(c / 100) >= fair + EXIT_EDGE), None) if fair is not None else None
        out.append({'market': r['market'], 'name': kalshi_names.name(con, r['market']), 'side': r['side'], 'scanners': scanners,
                    'fair': fair, 'tp': tp,
                    'exit_rule': (f"sell when the {r['side'].upper()} bid reaches {tp:.2f} (model value {fair:.2f} + fee + 1c); "
                                  'the model is re-run every cycle, so this level moves with it' if tp else
                                  'hold to settlement: the model value is too high to beat after fees') if fair is not None
                                 else 'hold to settlement: no live model value for this market',
                    'contracts': r['contracts'], 'avg_price': r['cost'] / r['contracts'], 'cost': basis, 'mark': px,
                    'value': value, 'pnl': value - basis if value is not None else None, 'opened_at': r['opened_at'],
                    'close_at': r['close_at'], 'mark_at': r['mark_at']})
    return out


def settle(con, now: str | None = None) -> list[dict]:
    """Pay out filled orders whose signal has settled (the scanners resolve signals). An order on a voided signal
    (resolved without an outcome: Kalshi voided the market or no longer serves it) is refunded in full, cost and
    fee, as Kalshi refunds a voided market, with ``exit_reason`` 'void' and no P&L."""
    schema(con)
    now = now or datetime.now(timezone.utc).isoformat(timespec='seconds')
    rows = con.execute('SELECT p.*, s.outcome AS s_outcome FROM paper_orders p JOIN signals s ON s.id=p.signal_id '
                       'WHERE p.resolved_at IS NULL AND s.resolved_at IS NOT NULL').fetchall()
    done = []
    for r in rows:
        y = r['s_outcome']
        if y is None:
            con.execute("UPDATE paper_orders SET resolved_at=?, pnl=0.0, exit_reason='void' WHERE id=?", (now, r['id']))
            continue
        won = (y if r['side'] == 'yes' else 1 - y) if r['contracts'] else 0.0
        pnl = r['contracts'] * won - r['cost'] - r['fee']
        con.execute('UPDATE paper_orders SET resolved_at=?, outcome=?, pnl=? WHERE id=?', (now, y, pnl, r['id']))
        if r['contracts']:
            done.append({'market': r['market'], 'side': r['side'], 'contracts': r['contracts'], 'pnl': pnl})
    return done


def summary(con, limit: int = 40) -> dict:
    schema(con)
    acct = equity(con)
    open_positions = positions(con)
    unrealized = sum(p['pnl'] for p in open_positions if p['pnl'] is not None)
    orders = [dict(r) for r in con.execute('SELECT * FROM paper_orders ORDER BY created_at DESC LIMIT ?', (limit,))]
    for o in orders:
        o['levels'] = json.loads(o['levels'] or '[]')
        o['name'] = kalshi_names.name(con, o['market'])
    by = {}
    for r in con.execute('SELECT scanner, COUNT(*) n, SUM(contracts>0) filled, SUM(contracts) contracts, '
                         'SUM(CASE WHEN resolved_at IS NOT NULL THEN pnl END) pnl, SUM(fee) fees, '
                         'SUM(CASE WHEN contracts>0 THEN (avg_price-limit_price)*contracts END) slip, '
                         'SUM(CASE WHEN resolved_at IS NULL AND contracts>0 THEN 1 ELSE 0 END) open, '
                         "SUM(CASE WHEN resolved_at IS NOT NULL AND contracts>0 AND pnl>0 THEN 1 ELSE 0 END) wins, "
                         "SUM(CASE WHEN resolved_at IS NOT NULL AND contracts>0 AND COALESCE(exit_reason,'')<>'void' THEN 1 ELSE 0 END) settled "
                         'FROM paper_orders GROUP BY scanner'):
        by[r['scanner']] = {'orders': r['n'], 'filled': r['filled'] or 0, 'contracts': r['contracts'] or 0,
                            'pnl': r['pnl'] or 0.0, 'fees': r['fees'] or 0.0, 'open': r['open'] or 0,
                            'settled': r['settled'] or 0, 'win_rate': (r['wins'] or 0) / r['settled'] if r['settled'] else None,
                            'fill_rate': (r['filled'] or 0) / r['n'] if r['n'] else None,
                            'slippage_per_contract': (r['slip'] or 0) / r['contracts'] if r['contracts'] else None}
    curve, running = [], BANKROLL
    for r in con.execute('SELECT resolved_at, pnl FROM paper_orders WHERE resolved_at IS NOT NULL AND contracts>0 ORDER BY resolved_at'):
        running += r['pnl']
        curve.append([r['resolved_at'], round(running, 2)])
    peak, dd = BANKROLL, 0.0
    for _, v in curve:
        peak = max(peak, v)
        dd = min(dd, v / peak - 1)
    exits_ = [dict(r) for r in con.execute("SELECT exit_reason reason, COUNT(*) n, SUM(pnl) pnl FROM paper_orders WHERE exit_reason IS NOT NULL "
                                           "GROUP BY exit_reason")]
    return {'simulated': True, 'bankroll': BANKROLL, **{k: round(v, 2) for k, v in acct.items()}, 'unrealized': round(unrealized, 2),
            'equity_mtm': round(acct['equity'] + unrealized, 2), 'return': acct['realized'] / BANKROLL,
            'max_drawdown': dd, 'by_scanner': by, 'curve': curve, 'orders': orders, 'positions': open_positions,
            'exits': exits_,
            'rules': f'quarter-Kelly, ≤{MAX_ORDER:.0%} of equity per order, ≤{MAX_EVENT:.0%} per event, '
                     f'≤{MAX_OPEN:.0%} open; fills walk the production order book, taker fees included'}


def describe(row: dict) -> str:
    if not row['contracts']:
        return f"skipped {row['side'].upper()} {row['market']} ({row['reason']})"
    return f"bought {row['contracts']} {row['side'].upper()} {row['market']} @ {row['avg_price']:.3f} (${row['cost'] + row['fee']:,.2f})"


def log_cycle(placed: list[dict], settled: list[dict], exited: list[dict] | None = None) -> None:
    for e in exited or []:
        activity.log('sim', f"Simulation sold {e['contracts']} {e['side'].upper()} {e['market']} @ {e['price']:.3f} "
                              f"({e['reason']}; model value {e['fair']:.2f}): {'+' if e['pnl'] >= 0 else '-'}${abs(e['pnl']):,.2f}", venue='kalshi')
    filled = [r for r in placed if r['contracts']]
    if filled:
        activity.log('sim', 'Simulation: ' + '; '.join(describe(r) for r in filled[:6])
                     + (f' (+{len(filled) - 6} more)' if len(filled) > 6 else ''), venue='simulation')
    if settled:
        total = sum(r['pnl'] for r in settled)
        wins = sum(r['pnl'] > 0 for r in settled)
        activity.log('sim', f"Simulation settled {len(settled)} positions ({wins} won): "
                                   f"{'+' if total >= 0 else '-'}${abs(total):,.2f}", venue='kalshi')

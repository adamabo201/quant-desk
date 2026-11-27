"""Real orders on the user's Kalshi demo account for scanner signals.

This is the Kalshi counterpart of the Alpaca strategy trader: every number here comes from
the Kalshi demo API (balance, positions, orders, fills). Nothing is simulated.

* Which signals: the Kalshi scanners that are allowed to trade (``paper_book.SCANNERS``), unless
  their scorecard is failing; ``paper_book.EARN_FIRST`` scanners (event_consensus) wait for a promising scorecard;
  crypto_fair, asset_fair and weather_fair stopped on 2026-11-22 and may not trade at all. Resting entries of a scanner that may no longer
  trade are cancelled at the start of the next cycle (``withdraw``); what already filled is left to settle.
  AI forecasts, curated and the desk analyst's, trade by the user's decision of 2026-09-25; their
  scorecards are split by author (``scanners.scorecards``). A forecast stored with ``review_flags``, or a curated one
  whose ``review_by`` has passed, opens no new entry (``review_hold``, the ``forecast_review`` rung, #2850); the skip
  names the flag, and the bets it already holds exit and settle as below.
* Budget: quarter-Kelly on the signal's probability (at the price actually paid, fee included), at most
  2% of the demo account per order, 6% per event and 50% in total, measured on the real balance and
  exposure. Resting buy orders count at full value (they can fill at any moment). So the budget frees up,
  the bot's orders past their rest time are cancelled *before* new signals are sized, and when the budget
  is short the cycle's signals are served largest edge after fee first, not first come.
* Price (``entry_price``): a buy never pays more than ``max_limit`` = the highest cent price P with
  P + fee(P) <= model probability - 1c (fee = the exact taker fee ceil(0.07·C·P·(1−P)), stressed: maker
  fills are charged the taker fee too). If the demo book's best ask is at or below that, the order takes
  it (limit = best ask); otherwise it bids 1c above the demo's best bid, capped at ``max_limit`` (or, on an
  empty book, the signal's price, capped). The 2026-09-25 log showed about 5% of orders filling when they
  rested at the signal's production price in the thin demo book.
* Size vs depth: an order never exceeds what the demo book shows: the contracts it can take at its limit
  plus max(``DEPTH_FLOOR``, the size shown at the touch). 300 contracts are not rested into a 10-lot book.
* Rest: good-till-cancelled, cancelled after ``FAST_REST_MINUTES`` (3) on fast crypto markets and
  ``REST_MINUTES`` (10) elsewhere, or two minutes before the market closes. The demo exchange is thin,
  so many signals still end "cancelled, nothing filled": that is the truthful outcome, recorded as such.
* Shards: collateral must sit on the market's exchange shard. It is moved proactively, at most once every
  ``REBALANCE_MINUTES``, toward per-shard floors in proportion to where the last day's signals of scanners that
  may still trade went, never inside an order. A transfer rejected as insufficient_balance is retried once at
  half the amount. An order whose shard is short (a failed transfer, or a shard that became active since the
  last rebalance) is skipped with the reason; it does not error.
* Exits: a held position is re-valued each cycle by the model that opened it (as in the
  simulation); when the demo bid pays more than that value plus fees and 1c, it is sold with
  an immediate-or-cancel order that cannot fill below that level. Only scanners that may still trade exit; the bets of
  a shadow-only scanner (e.g. crypto_fair since 2026-09-26) settle (``exits``, issue #41).
* Noise: identical repeated problems (errors, skip reasons) reach the activity log at most every
  ``LOG_EVERY_MINUTES`` with a repeat count; each cycle's counters are kept (``orders_view()['last_cycle']``).

The simulation in ``paper_book`` keeps measuring what the same signals would do against the
deep production order book; the two together separate "no edge" from "no liquidity".

Which control holds the entries: ``python -m lab.predmarkets.kalshi_trader --ladder-report --days 14`` (read-only:
counts each entry's receipt by the ``KALSHI_LADDER`` rung that withheld it, how often ``MAX_ORDER`` set the size and
the share of demo equity at risk; ``ladder_report``, #2621). The limits change only on the owner's yes to its numbers.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone

from lab.trading import safety
from lab.predmarkets import kalshi_names, paper_book
from lab.core import activity
from lab.core.clock import now as _now
from lab.predmarkets.kalshi_account import fee

_logger = logging.getLogger(__name__)

KELLY, MAX_ORDER, MAX_EVENT, MAX_OPEN = 0.25, 0.02, 0.06, 0.50
REST_MINUTES = 10          # slow markets (macro, commodities, AI forecasts)
FAST_REST_MINUTES = 3      # hourly/daily crypto: the price has moved on after a few minutes
FAST_SERIES = ('KXBTC', 'KXETH')
BUFFER = 0.02              # collateral per contract kept for fees
EDGE_MIN = 0.01            # a buy keeps at least 1c of model edge after the taker fee
DEPTH_FLOOR = 10           # contracts an order may rest beyond what the demo book shows
REBALANCE_MINUTES = 10     # at most one round of shard transfers per this many minutes
MIN_TRANSFER = 2.0         # dollars; smaller shard gaps are left alone
LOG_EVERY_MINUTES = 30     # identical problems reach the activity log at most this often


def schema(con) -> None:
    con.execute('''CREATE TABLE IF NOT EXISTS demo_orders(id INTEGER PRIMARY KEY, kind TEXT, signal_id TEXT UNIQUE,
        at TEXT, scanner TEXT, ticker TEXT, event TEXT, side TEXT, contracts INTEGER, limit_price REAL, shard INTEGER,
        order_id TEXT, status TEXT, filled REAL, avg_price REAL, reason TEXT, closed_at TEXT, close_time TEXT)''')
    cols = {r[1] for r in con.execute('PRAGMA table_info(demo_orders)')}
    if 'reported' not in cols:  # fills already announced; existing fills count as announced
        con.execute('ALTER TABLE demo_orders ADD COLUMN reported REAL')
        con.execute('UPDATE demo_orders SET reported = filled')
    # decision_price and split (#529 item 5): the price the order was decided on (an entry: the signal's production
    # price; an exit: the best demo bid the sale was decided on) and an exit's per-scanner split (JSON, ``_exit_split``),
    # both read by the ledger (``lab.accounting.ledger._KalshiSources``) and by nothing that sizes or sends.
    for col, kind in (('rest_minutes', 'INTEGER'), ('edge', 'REAL'), ('seen_at', 'TEXT'), ('decision_price', 'REAL'),
                      ('split', 'TEXT'), ('checks', 'TEXT')):  # checks: the entry's receipt (JSON, ``order_checks``)
        if col not in cols:
            con.execute(f'ALTER TABLE demo_orders ADD COLUMN {col} {kind}')
    con.execute('CREATE TABLE IF NOT EXISTS demo_state(key TEXT PRIMARY KEY, value TEXT)')


def _state(con, key: str):
    row = con.execute('SELECT value FROM demo_state WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _loads(text):
    """A JSON column's value, None when empty or unreadable (never raises)."""
    try:
        return json.loads(text) if text else None
    except (TypeError, ValueError):
        return None


def _set_state(con, key: str, value) -> None:
    con.execute('INSERT OR REPLACE INTO demo_state(key, value) VALUES(?, ?)', (key, json.dumps(value, default=str)))


def _clock() -> datetime:
    """The wall clock now (patched in tests). ``_now`` is the cycle's start; this is read after an exchange call."""
    return datetime.now(timezone.utc)


def _seen(now: datetime, o: dict | None = None) -> str:
    """When the bot saw an order's fill count: the wall clock after the exchange answered (the call it follows has
    returned), or the exchange's own update time on the order when that is later (clock skew), and never before the
    cycle's ``now``. At or after every fill that answer counted. Astra's re-review of PR #107: ``closed_at`` is the
    cycle's start, taken before the read, so a fill landing during the cycle was dated before it."""
    stamps = [now, _clock()] + [_when(o.get(k)) for k in ('last_update_time', 'updated_time', 'last_updated_ts')
                                if isinstance(o, dict) and o.get(k)]
    return max(t for t in stamps if t is not None).isoformat(timespec='microseconds')


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='seconds')


def _short(e: Exception, n: int = 160) -> str:
    return str(e)[:n] or type(e).__name__


def _position_side(p: dict) -> tuple[str, int]:
    q = float(p.get('position_fp') or p.get('position') or 0)
    return ('yes' if q > 0 else 'no'), int(abs(q))


def _when(stamp) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def bot_holds(con, now: datetime) -> dict[str, datetime | None]:
    """The markets on which ``demo_orders`` says the bot holds contracts and that have not closed yet: ticker -> a time at
    or after the bot's last fill there, or None when that time is unknown. Contracts are netted as the exchange nets
    them: YES entries minus YES exits minus (NO entries minus NO exits), per ticker, so two scanners on opposite sides of
    one market hold nothing (risk, PR #107). A read only (the hedge job calls it from its own thread): no table yet
    means no bets.

    The fill time: ``at`` is when an order was *sent*, and a resting order fills later (Astra's review of PR #107: sent
    10:00, a flat snapshot at 10:05, the fill at 10:10, a stale read of that snapshot at 10:11 passed as fresh). A row's
    ``seen_at`` is stamped after the exchange call that last counted its fills (``_seen``: ``manage``, ``withdraw``, an
    IOC exit), so it is at or after its last fill; rows written before that column fall back to ``closed_at`` (the
    cycle's start). While any filled row of the market is still open (resting, partly filled, or cancelled on a count
    not yet re-read), its fills can still grow: the time is unknown (None).

    The table's shape is checked first, and nothing is migrated here (the hedge job reads on its own connection; a
    concurrent ALTER is ``schema``'s job, on the trader's): no ``demo_orders`` table means no bets; a table from before
    ``seen_at`` (production until the trader's first ``schema`` after the deploy) gives every held market an unknown
    fill time, so a flat row proves nothing and an empty read is not trusted; any other database error is raised, so
    the caller holds rather than trusting "no bets" (Astra's reciprocal review of PR #107)."""
    cols = {r[1] for r in con.execute('PRAGMA table_info(demo_orders)')}
    if not cols:
        return {}
    seen = 'MAX(COALESCE(seen_at, closed_at))' if 'seen_at' in cols else 'NULL'
    rows = con.execute(f"SELECT ticker, MAX(close_time) close_time, {seen} seen, "
                       "SUM(CASE WHEN closed_at IS NULL THEN 1 ELSE 0 END) open_rows, "
                       "SUM((CASE WHEN kind='entry' THEN filled ELSE -filled END) * (CASE WHEN side='no' THEN -1 ELSE 1 END)) net "
                       "FROM demo_orders WHERE filled > 0 GROUP BY ticker").fetchall()
    out = {}
    for r in rows:
        closes = _when(r['close_time'])
        # a row without a close time says nothing about now (the six-read rule in ``Kalshi.positions`` still covers it)
        if abs(r['net'] or 0) >= 1 and closes is not None and closes > now:
            out[r['ticker']] = None if r['open_rows'] or r['seen'] is None else _when(r['seen'])
    return out


def unconfirmed_bets(con, k, held: list, now: datetime) -> list[str]:
    """The bot's open bets (``bot_holds``) that this positions read does not account for: neither held (``held``, the
    open positions) nor listed flat with a ``last_updated_ts`` at or after the bot's last fill on that market (a flat
    row newer than the fill proves the position is gone: settled early, netted, closed by hand). When the fill time is
    unknown, a flat row proves nothing. The demo API's stale snapshot answers with no rows, or with rows older than the
    bot's fills (QA, risk and Astra, PR #107)."""
    holds = bot_holds(con, now)
    if not holds:
        return []
    open_ = {p.get('ticker') for p in held or []}
    listed = {r.get('ticker'): _when(r.get('last_updated_ts')) for r in getattr(k, 'positions_rows', None) or []}
    return sorted(t for t, filled_by in holds.items()
                  if t not in open_ and not (filled_by is not None and listed.get(t) is not None and listed[t] >= filled_by))


def positions_trusted(con, k, held: list, now: datetime) -> bool:
    """May this positions read be acted on? Not when the demo client could not confirm it (``Kalshi.positions``), and
    not while it leaves one of the bot's open bets unaccounted for (``unconfirmed_bets``): three stale reads, all
    empty, once let an order be sized past the event limit (QA, PR #107)."""
    return bool(getattr(k, 'positions_confirmed', True)) and not unconfirmed_bets(con, k, held, now)


READS_DISAGREED = "the demo account's balance or positions reads disagreed (stale snapshots): no order this cycle"
NAMED_BETS = 3  # unaccounted bets a skip reason names; the rest are counted


def entry_gate(con, k, bal: dict, held: list, now: datetime) -> dict:
    """May entries be sized on these reads? One rule for ``place`` and ``account_view`` (#465). Closed (``blocked``):

    * cause ``reads``: the demo API's balance or positions reads disagreed (``Kalshi.balance``, ``Kalshi.positions``,
      a stale snapshot). Transient: ``READS_DISAGREED``, no bet named;
    * cause ``unaccounted_bets``: the positions read leaves one of the bot's open bets unaccounted for
      (``unconfirmed_bets``). A stale empty read clears on the next cycle; a bet that is gone (a demo reset, an exit
      the bot did not record) keeps entries closed until that market's close_time, which can be weeks away. The reason
      names each bet's ticker and close_time (``demo_orders``), so the skip never reads like a one-cycle hiccup.

    The order of the checks is ``positions_trusted``'s: a read that disagreed is not looked at further, so the bets
    (``bot_holds``, which raises on a database error) are read only for confirmed reads. ``bets``: [{ticker,
    close_time}]."""
    if not bal.get('confirmed', True) or not getattr(k, 'positions_confirmed', True):
        return {'blocked': True, 'cause': 'reads', 'bets': [], 'reason': READS_DISAGREED}
    missing = unconfirmed_bets(con, k, held, now)
    if not missing:
        return {'blocked': False, 'cause': None, 'bets': [], 'reason': None}
    closes = dict(con.execute(f"SELECT ticker, MAX(close_time) FROM demo_orders WHERE filled > 0 AND ticker IN "
                              f"({','.join('?' * len(missing))}) GROUP BY ticker", missing).fetchall())
    bets = [{'ticker': t, 'close_time': closes.get(t)} for t in missing]

    def closes_at(b):
        t = _when(b['close_time'])
        return t.strftime('%Y-%m-%d %H:%M UTC') if t else 'unknown'
    named = ', '.join(f"{b['ticker']} (closes {closes_at(b)})" for b in bets[:NAMED_BETS])
    more = f' and {len(bets) - NAMED_BETS} more' if len(bets) > NAMED_BETS else ''
    return {'blocked': True, 'cause': 'unaccounted_bets', 'bets': bets,
            'reason': f"the demo positions read does not account for the bot's bet{'s' if len(bets) > 1 else ''} on "
                      f"{named}{more}: no order this cycle (a stale read clears next cycle; a bet gone in a demo reset "
                      f"or an exit the bot did not record keeps entries closed until its market closes)"}


def track_gate(con, gate: dict, now: datetime) -> dict:
    """``gate`` with ``since``: when the account job's reads first found entries closed, kept across its runs (and
    restarts) in ``demo_state`` key ``entry_gate``, whose only writer is ``account_view``; the first open read clears
    it. ops/jobs/alerts.py's ``kalshi-entries`` class alerts past 2 h of it (#465)."""
    prev = _state(con, 'entry_gate')
    if not gate['blocked']:
        if prev is not None:
            con.execute("DELETE FROM demo_state WHERE key='entry_gate'")
        return {**gate, 'since': None}
    since = (prev or {}).get('since')
    if not since:
        since = _iso(now)
        _set_state(con, 'entry_gate', {'since': since})
    return {**gate, 'since': since}


def exposure(k, positions: list | None = None) -> tuple[float, dict[str, float]]:
    """Money at risk now: open positions plus resting buy orders at full value (what they cost, fee included,
    if they fill), total and per event. ``positions``: a read already made this cycle (else it is read here)."""
    per_event: dict[str, float] = {}
    for p in (k.positions() if positions is None else positions):
        per_event[p['ticker'].rsplit('-', 1)[0]] = per_event.get(p['ticker'].rsplit('-', 1)[0], 0.0) + float(p.get('market_exposure_dollars') or 0)
    for o in k.resting_orders():
        side = o.get('outcome_side') or o.get('side')
        price = float(o.get('yes_price_dollars') or 0) if side in ('yes', 'bid') else float(o.get('no_price_dollars') or 0)
        ev = o['ticker'].rsplit('-', 1)[0]
        per_event[ev] = per_event.get(ev, 0.0) + (price + fee(price)) * float(o.get('remaining_count_fp') or 0)
    return sum(per_event.values()), per_event


# ------------------------------------------------------------------ pricing and size

def max_limit(p: float) -> float | None:
    """The highest cent price P a buy of a side with probability ``p`` may pay: P + fee(P) <= p - 1c."""
    return next((c / 100 for c in range(99, 0, -1) if c / 100 + fee(c / 100) <= p - EDGE_MIN + 1e-9), None)


def entry_price(p: float, book: dict, side: str, signal_price: float) -> dict | None:
    """Limit, rule and depth cap for buying ``side`` against the demo book (``orderbook_fp``).

    Take the best ask when it is still worth it after the taker fee (at or below ``max_limit``);
    otherwise bid 1c over the best bid (on an empty bid side: the signal's price), capped at ``max_limit``.
    Size cap: contracts takeable at the limit plus max(DEPTH_FLOOR, size shown at the touch). ``empty``: the order
    would rest with no demo bid on its side and no ask worth taking; ``place`` sends no such entry (NO_DEMO_BID: on
    2026-10-23, 102 of the last 200 demo entries had rested against nothing and been cancelled unfilled, so the demo
    fill rate measured the empty synthetic book, not the signals)."""
    limit = max_limit(p)
    if limit is None:
        return None
    asks, bids = paper_book.asks(book, side), paper_book.bids(book, side)
    best_ask, best_bid = (asks[0] if asks else None), (bids[0] if bids else None)
    if best_ask and best_ask[0] <= limit + 1e-9:
        price = best_ask[0]
        takeable = sum(q for pr, q in asks if pr <= price + 1e-9)
        how = f'took the demo ask {price:.2f}'
    else:
        takeable = 0.0
        if best_bid:
            price = min(round(best_bid[0] + 0.01, 4), limit)
            how = (f'bid {price:.2f} over the demo bid {best_bid[0]:.2f}' if price > best_bid[0] + 1e-9 else
                   f'bid {price:.2f} (the demo bid {best_bid[0]:.2f} is at or above the +EV limit)')
        else:
            price = max(0.01, min(round(signal_price, 4), limit))
            how = f'bid {price:.2f} (no demo bid)'
        if best_ask:
            how += f'; ask {best_ask[0]:.2f} not worth taking'
    touch = max(best_ask[1] if best_ask else 0.0, best_bid[1] if best_bid else 0.0)
    edge = p - price - fee(price)
    return {'price': round(price, 4), 'limit': limit, 'edge': edge, 'cap': int(takeable + max(DEPTH_FLOOR, touch)),
            'how': f'{how}; edge {edge * 100:.1f}c after fee', 'empty': not takeable and not best_bid}


def rest_minutes(signal: dict, now: datetime) -> int:
    """How long an entry may rest: 3 minutes on fast crypto markets, 10 elsewhere."""
    series = signal['market'].split('-')[0]
    closes = signal.get('close_at')
    soon = True
    if closes:
        try:
            soon = datetime.fromisoformat(closes.replace('Z', '+00:00')) - now <= timedelta(days=1)
        except ValueError:
            pass
    fast = series.startswith(FAST_SERIES)
    return FAST_REST_MINUTES if fast and soon else REST_MINUTES


# ------------------------------------------------------------------ shards

def shard_floors(con, equity: float, cash: float, active: list[int], now: datetime, statuses: dict | None = None) -> dict[int, float]:
    """Cash each shard should hold: the open-risk budget split by where the last day's signals (and this
    cycle's) traded, at least one event's budget per active shard, scaled down to the cash there is.
    With ``statuses``, only signals of scanners that may trade now count (``paper_book.allowed``): after crypto_fair
    went shadow-only on 2026-09-26 its last day of crypto entries kept ~$415 reserved on crypto shard 2, where nothing
    trades, while shard 0 was held to one event's budget."""
    counts: dict[int, int] = {}
    for r in con.execute("SELECT shard, scanner, ticker FROM demo_orders WHERE kind='entry' AND shard IS NOT NULL AND at >= ?",
                         (_iso(now - timedelta(days=1)),)):
        if statuses is None or paper_book.allowed({'scanner': r['scanner'], 'market': r['ticker'] or ''}, statuses):
            counts[int(r['shard'])] = counts.get(int(r['shard']), 0) + 1
    for s in active:
        counts[s] = counts.get(s, 0) + 1
    total = sum(counts.values())
    if not total:
        return {}
    floors = {s: max(equity * MAX_EVENT, equity * MAX_OPEN * n / total) for s, n in counts.items()}
    scale = min(1.0, cash / sum(floors.values())) if sum(floors.values()) > 0 else 0.0
    return {s: round(f * scale, 2) for s, f in floors.items()}


def _api_error(e: Exception, n: int = 200) -> str:
    """Kalshi's status, code and message (``400 insufficient_balance: ...``) rather than the request line and a
    body cut off before its message, which is all the 2026-09-25 transfer errors showed."""
    brief = getattr(e, 'brief', None)
    return (brief() if callable(brief) else str(e))[:n] or type(e).__name__


def _insufficient(e: Exception) -> bool:
    return getattr(e, 'status', None) == 400 and (getattr(e, 'code', None) == 'insufficient_balance' or 'insufficient_balance' in str(e))


def _cents_down(x: float) -> float:
    """Dollars rounded down to the cent: a transfer never asks for more than the shard holds (Astra, PR #107: $52.7671
    rounded to $52.77 was rejected again)."""
    return math.floor(x * 100 + 1e-6) / 100


def _shard_available(k, shard: int) -> float | None:
    """What a transfer out of ``shard`` can move: the shard's own balance read (``Kalshi.balance(exchange_index)``),
    when the demo API's reads of it agreed; else None."""
    try:
        b = k.balance(shard)
    except Exception:
        return None
    return float(b['total_usd']) if b.get('confirmed', True) else None


def rebalance_shards(con, k, shards: dict, equity: float, active: list[int], now: datetime, statuses: dict | None = None,
                     confirmed: bool = True) -> dict:
    """Move cash toward the shard floors, at most one round every REBALANCE_MINUTES. Transfers are sent
    once (no idempotency key); the first failure ends the round and is reported, never raised.

    Why transfers out of shard 0 were rejected (2026-09-25 18:05, 21:49, 00:05 UTC: the same ~$400 transfer, 400
    insufficient_balance every round, while the breakdown said shard 0 could afford it): the demo API answers some
    balance reads from an older snapshot of the account (``Kalshi.balance``). In that snapshot shard 0 holds $898.74
    and shard 2 $19.25; the account's real shard 0 held about $41-53 (read-only reads, 2026-09-26). A round planned on
    the stale breakdown asked shard 0 for money it did not have. So:
    * ``shards`` comes from a confirmed balance read, and a round whose read was not confirmed (``confirmed`` False)
      moves nothing and is retried next cycle.
    * A transfer rejected as insufficient_balance moved nothing: the source shard's transferable cash is read again on
      its own (``_shard_available``) and the transfer is sent once more, cut to that shard's surplus over its floor
      (nothing to spare ends the round with that reason); only when that read fails is half the amount sent instead
      (the fallback). Either way that source is not drawn on again this round, and an error names the breakdown the
      round was planned on."""
    if safety.staging():  # STAGING=1: no shard transfer
        return safety.skipped('kalshi_trader.rebalance_shards', shards={int(s): float(v) for s, v in shards.items()},
                              transfers=[], error=None, at=None)
    last = _state(con, 'rebalance') or {}
    shards = {int(s): float(v) for s, v in shards.items()}
    out = {'shards': shards, 'transfers': [], 'error': last.get('error'), 'at': last.get('at')}
    if last.get('at') and now - datetime.fromisoformat(last['at']) < timedelta(minutes=REBALANCE_MINUTES):
        out['next'] = _iso(datetime.fromisoformat(last['at']) + timedelta(minutes=REBALANCE_MINUTES))
        return out
    if not confirmed:  # never move money on a breakdown the demo API may have served from a stale snapshot
        return {**out, 'error': 'shard balances not confirmed (the demo API\'s reads disagreed): no transfer this cycle'}
    floors = shard_floors(con, equity, sum(max(v, 0) for v in shards.values()), active, now, statuses)
    deficits = {s: f - shards.get(s, 0.0) for s, f in floors.items() if f - shards.get(s, 0.0) >= MIN_TRANSFER}
    if not deficits:
        return {**out, 'error': None}
    surplus = {s: v - floors.get(s, 0.0) for s, v in shards.items() if v - floors.get(s, 0.0) >= MIN_TRANSFER}
    error = None
    for dest, need in sorted(deficits.items(), key=lambda x: -x[1]):
        while need >= MIN_TRANSFER and surplus and not error:
            src = max(surplus, key=surplus.get)
            amount = _cents_down(min(need, surplus[src]))
            move = {'amount': amount, 'from': src, 'to': dest}
            try:
                k.transfer(amount, src, dest)
            except Exception as e:
                planned = ' (planned on shards ' + ', '.join(f'{s}: ${v:.2f}' for s, v in sorted(shards.items())) + ')'
                failed = f'transfer ${amount:.2f} from shard {src} to {dest} failed: {_api_error(e)}'
                if not _insufficient(e):
                    error = failed + planned
                    break
                avail = _shard_available(k, src)
                retry = _cents_down(min(amount, avail - floors.get(src, 0.0))) if avail is not None else _cents_down(amount / 2)
                how = f'; shard {src} holds ${avail:.2f}' if avail is not None else f'; shard {src} not readable, sent half'
                if retry < MIN_TRANSFER:
                    error = failed + (f'{how}, nothing to spare over its floor' if avail is not None else '') + planned
                    break
                try:
                    k.transfer(retry, src, dest)
                except Exception as e2:
                    error = f'{failed}; ${retry:.2f} failed too: {_api_error(e2, 120)}{how}{planned}'
                    break
                move = {'amount': retry, 'from': src, 'to': dest, 'reduced_from': amount, 'rejected': _api_error(e, 120),
                        'available': avail}
                surplus[src] = 0.0  # the shard held less than planned: draw on it no more this round
            out['transfers'].append(move)
            shards[src] -= move['amount']
            shards[dest] = shards.get(dest, 0.0) + move['amount']
            surplus[src] -= move['amount']
            if surplus[src] < MIN_TRANSFER:
                del surplus[src]
            need -= move['amount']
    if out['transfers'] or error:
        # the exchange's numbers, not ours (a 504 on a transfer may still have moved the money), when confirmed; if they
        # cannot be confirmed, where the collateral is is unknown and ``place`` sends nothing this cycle (Astra, PR #107)
        try:
            after = k.balance()
            if after.get('confirmed', True):
                shards = {int(s): float(v) for s, v in after['shards'].items()}
            else:
                out['collateral_unconfirmed'] = True
        except Exception:
            out['collateral_unconfirmed'] = True
    out.update(shards=shards, error=error, at=_iso(now), floors=floors, ran=True)
    _set_state(con, 'rebalance', {'at': _iso(now), 'error': error, 'transfers': out['transfers'], 'floors': floors})
    return out


# ------------------------------------------------------------------ entries

# ------------------------------------------------------------------ the entry receipt (checks)
# Display and audit only: each entry row records which controls it cleared, in ladder order, written as the cycle
# decides it and never read to size, send or skip an order. The equity trader's receipt is ``lab.trading.live.order_checks``.

KALSHI_LADDER = ('switch', 'earn_first', 'forecast_review', 'entry_gate', 'demo_bid', 'edge', 'risk_limit', 'event_limit', 'depth',
                 'collateral')
UNDER_REVIEW = 'forecast under review'  # the forecast_review rung's skip: an entry sized on a flagged or overdue forecast


def review_hold(signal: dict) -> list[str]:
    """The review flags an ``ai_forecast`` signal carries (``scanners.review_hold``, written into its meta when the
    scanner recorded it): non-empty means no new demo entry on it (#2850). Exits, settlement and every other scanner
    never read this. An unreadable meta holds nothing (the scanner wrote it; the other rungs still apply)."""
    if signal.get('scanner') != 'ai_forecast':
        return []
    flags = _meta(signal).get('review_flags')
    return [str(x) for x in flags if x] if isinstance(flags, list) else []


def _meta(signal: dict) -> dict:
    """A signal's meta as a dict, empty when missing or unreadable (never raises)."""
    meta = signal.get('meta')
    meta = meta if isinstance(meta, dict) else _loads(meta)
    return meta if isinstance(meta, dict) else {}


def order_checks(cleared: dict, withheld_by: str | None = None, detail: str | None = None, unchecked: str | None = None) -> dict:
    """The receipt of one entry row: ``{passed, of, ladder: [{name, status, detail}]}`` in KALSHI_LADDER order.
    ``cleared`` maps each rung the cycle passed to its detail; ``withheld_by`` names the rung that skipped the entry
    (``detail`` says why) and ``unchecked`` the rung whose read failed. A rung before that one the cycle did not
    evaluate (the limits, when the collateral read fails first) is ``n/a: not evaluated``; every rung after it is
    ``n/a: not reached``. ``passed`` and ``of`` count the rungs that are not ``n/a``. Never raises."""
    try:
        ladder, reached = [], True
        for name in KALSHI_LADDER:
            if not reached:
                status, d = 'n/a', 'not reached'
            elif name == withheld_by:
                status, d, reached = 'withheld', detail, False
            elif name == unchecked:
                status, d, reached = 'unchecked', detail, False
            elif name in cleared:
                status, d = 'passed', cleared[name]
            elif withheld_by or unchecked:
                status, d = 'n/a', 'not evaluated'
            else:
                status, d, reached = 'n/a', 'not reached', False
            ladder.append({'name': name, 'status': status, 'detail': d})
        counted = [r for r in ladder if r['status'] != 'n/a']
        return {'passed': sum(1 for r in counted if r['status'] == 'passed'), 'of': len(counted), 'ladder': ladder}
    except Exception:
        _logger.exception("order checks: receipt not built")
        return {'passed': 0, 'of': 1, 'ladder': [{'name': 'receipt', 'status': 'unchecked', 'detail': 'the receipt itself failed (logged)'}]}


def _skip(row: dict, cleared: dict, rung: str, reason: str, unchecked: bool = False) -> None:
    """Record a skipped entry: its reason and the receipt naming the rung that held it (or whose read failed)."""
    row['reason'] = reason
    row['checks'] = order_checks(cleared, unchecked=rung, detail=reason) if unchecked else order_checks(cleared, rung, reason)


def place(con, k, signals: list[dict], statuses: dict, public, now: datetime | None = None) -> list[dict]:
    """Send this cycle's tradeable signals to the demo account."""
    if safety.staging():  # STAGING=1: no demo order, whatever KALSHI_DEMO_TRADING says
        return safety.skipped_list('kalshi_trader.place')
    schema(con)
    now = now or _now()
    todo = [s for s in signals if paper_book.allowed(s, statuses)
            and not con.execute('SELECT 1 FROM demo_orders WHERE signal_id=?', (s['id'],)).fetchone()]
    if not todo:
        return []
    manage(con, k, now, due_only=True)  # cancel the bot's stale resting orders first: they hold budget
    bal = k.balance()
    equity = bal['total_usd'] + bal['portfolio_value_usd']
    held = k.positions()
    at_risk, per_event = exposure(k, held)
    # Never size on reads the demo API may have served from a stale snapshot (``Kalshi.balance``/``positions``): a stale
    # positions read is empty, so the exposure would count nothing held. The skip names an unaccounted bet (#465).
    gate = entry_gate(con, k, bal, held, now)
    out, plans = [], []
    for s in todo:
        event = s['market'].rsplit('-', 1)[0]
        row = {'kind': 'entry', 'signal_id': s['id'], 'at': _iso(now), 'scanner': s['scanner'], 'ticker': s['market'], 'event': event,
               'side': s['side'], 'contracts': 0, 'limit_price': s['price'], 'shard': None, 'order_id': None, 'filled': 0.0,
               'avg_price': None, 'reason': None, 'close_time': s['close_at'], 'rest_minutes': rest_minutes(s, now), 'edge': None,
               'status': 'skipped', 'decision_price': _price_or_none(s.get('price'))}
        p = paper_book.side_probability(s)
        # the receipt: a row exists only for a signal ``paper_book.allowed`` let through, with the switch on
        cleared = {'switch': 'KALSHI_DEMO_TRADING on (the cycle places only while it is)', 'earn_first': (f"{s['scanner']} is promising on its own scorecard"
                   if s['scanner'] in paper_book.EARN_FIRST else f"{s['scanner']} may trade")}
        hold = review_hold(s)
        if hold:
            _skip(row, cleared, 'forecast_review', f"{UNDER_REVIEW}: {_meta(s).get('forecast_id')}: {'; '.join(hold)}")
            out.append(row)
            continue
        cleared['forecast_review'] = ('no review flag on the forecast, review_by not passed' if s['scanner'] == 'ai_forecast'
                                      else 'not an AI forecast')
        if gate['blocked']:
            _skip(row, cleared, 'entry_gate', gate['reason'])
            out.append(row)
            continue
        cleared['entry_gate'] = 'demo reads agree and every bet is accounted for'
        if max_limit(p) is None:
            _skip(row, cleared, 'edge', 'no edge after the taker fee at any price')
            out.append(row)
            continue
        cleared['edge'] = 'positive after the taker fee at some price'
        try:
            market = public(f"/markets/{s['market']}")['market']
            kalshi_names.remember(con, market)
            row['shard'] = int(market.get('exchange_index') or 0)  # known before any order, so a lost response can be managed
            book = public(f"/markets/{s['market']}/orderbook").get('orderbook_fp') or {}
        except Exception as e:
            row['status'] = 'error'
            _skip(row, cleared, 'demo_bid', f'demo market data: {_short(e)}', unchecked=True)
            out.append(row)
            continue
        quote = entry_price(p, book, s['side'], s['price'])
        row.update(limit_price=quote['price'], edge=round(quote['edge'], 4))
        if quote['empty']:
            _skip(row, cleared, 'demo_bid', f"{NO_DEMO_BID} on the {s['side'].upper()} side: {quote['how']}")
            out.append(row)
            continue
        cleared['demo_bid'] = quote['how']
        plans.append((row, s, p, quote, cleared))
    shards = rebalance_shards(con, k, bal['shards'], equity, [r['shard'] for r, *_ in plans], now, statuses,
                              confirmed=bal.get('confirmed', True))
    cash = shards['shards']
    if shards.get('collateral_unconfirmed'):
        for row, *_, cleared in plans:
            _skip(row, cleared, 'collateral', 'shard balances after the transfer round could not be confirmed: no order this cycle')
            out.append(row)
        plans = []
    for row, s, p, quote, cleared in sorted(plans, key=lambda x: -x[3]['edge']):  # the budget goes to the largest edge first
        price, shard, event = quote['price'], row['shard'], row['event']
        cost = price + fee(price)
        wanted = min(equity * KELLY * paper_book.kelly_fraction(p, cost), equity * MAX_ORDER)
        open_room, event_room = equity * MAX_OPEN - at_risk, equity * MAX_EVENT - per_event.get(event, 0.0)
        n = int(min(wanted, open_room, event_room) // cost) if min(wanted, open_room, event_room) > 0 else 0
        if wanted < cost:
            _skip(row, cleared, 'edge', 'edge too small to size')
        elif n < 1:
            if open_room < event_room:
                _skip(row, cleared, 'risk_limit', f'risk limit reached: ${at_risk:.0f} of ${equity * MAX_OPEN:.0f} at risk (resting orders count in full)')
            else:
                cleared['risk_limit'] = f'${at_risk:.0f} of ${equity * MAX_OPEN:.0f} at risk'
                _skip(row, cleared, 'event_limit', f'event limit reached: ${per_event.get(event, 0.0):.0f} of ${equity * MAX_EVENT:.0f}')
        else:
            cleared['edge'] = f"{quote['edge'] * 100:.1f}c after the taker fee; quarter-Kelly wants ${wanted:.0f}, at most {MAX_ORDER:.0%} of the account"
            cleared['risk_limit'] = f'${at_risk:.0f} of ${equity * MAX_OPEN:.0f} at risk'
            cleared['event_limit'] = f'${per_event.get(event, 0.0):.0f} of ${equity * MAX_EVENT:.0f} on {event}'
            notes = [quote['how']]
            if n > quote['cap']:
                n = quote['cap']
                notes.append(f"size capped at {n} by the demo book's depth")
                cleared['depth'] = notes[-1]
            else:
                cleared['depth'] = f"{n} within the demo book's depth of {quote['cap']}"
            affordable = int(max(cash.get(shard, 0.0), 0.0) // (price + BUFFER))
            if affordable < 1:
                why = (f"; {shards['error']}" if shards.get('error') else
                       f"; next shard rebalance by {shards['next'][11:16]} UTC" if shards.get('next') else '')
                _skip(row, cleared, 'collateral', f'shard {shard} holds ${cash.get(shard, 0.0):.2f}, not enough collateral{why}')
            else:
                cleared['collateral'] = f'shard {shard} holds ${cash.get(shard, 0.0):.2f}'
                if affordable < n:
                    n = affordable
                    notes.append(f'size cut to the ${cash.get(shard, 0.0):.2f} on shard {shard}')
                    cleared['collateral'] += f'; {notes[-1]}'
                row.update(contracts=n, reason='; '.join(notes), checks=order_checks(cleared))
                try:
                    yes_price = price if s['side'] == 'yes' else round(1 - price, 4)
                    o = k.order(s['market'], 'bid' if s['side'] == 'yes' else 'ask', yes_price, n, shard, tif='good_till_canceled',
                                client_order_id=f"lab-{s['id'][:18]}")
                    filled = float(o.get('fill_count') or 0)
                    row.update(order_id=o.get('order_id'), filled=filled, avg_price=price if filled else None,
                               status=f'filled {filled:g}/{n}' if filled >= n else f'resting, filled {filled:g}/{n}')
                    if o.get('recovered'):
                        row['reason'] += '; response lost, order found by its client id'
                    at_risk += n * cost
                    per_event[event] = per_event.get(event, 0.0) + n * cost
                    cash[shard] = cash.get(shard, 0.0) - n * (price + BUFFER)
                except Exception as e:
                    row.update(status='error', reason=f'order: {_short(e)}')
        out.append(row)
    for row in out:
        con.execute('INSERT OR IGNORE INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,shard,order_id,'
                    'status,filled,avg_price,reason,close_time,reported,rest_minutes,edge,decision_price,checks) VALUES(:kind,:signal_id,:at,'
                    ':scanner,:ticker,:event,:side,:contracts,:limit_price,:shard,:order_id,:status,:filled,:avg_price,:reason,'
                    ':close_time,:filled,:rest_minutes,:edge,:decision_price,:checks)',
                    {**row, 'checks': json.dumps(row['checks']) if row.get('checks') else None})
    _set_state(con, 'last_cycle', cycle_summary(out, now, k, shards))
    return out


def cycle_summary(rows: list[dict], now: datetime, k=None, shards: dict | None = None) -> dict:
    """Counters for one cycle's entries: what was sent, skipped (by reason) and failed (by error)."""
    skipped: dict[str, int] = {}
    errors: dict[str, int] = {}
    for r in rows:
        if r['status'] == 'skipped':
            skipped[_kind(r['reason'])] = skipped.get(_kind(r['reason']), 0) + 1
        elif r['status'] == 'error':
            errors[_kind(r['reason'])] = errors.get(_kind(r['reason']), 0) + 1
    shards = shards or {}
    return {'at': _iso(now), 'signals': len(rows), 'sent': sum(1 for r in rows if r['order_id']),
            'filled_at_once': sum(1 for r in rows if r['filled']), 'skipped': skipped, 'errors': errors,
            'retries': getattr(k, 'retries', 0), 'recovered_by_client_id': getattr(k, 'recovered', 0),
            'transfers': shards.get('transfers') or [], 'transfer_error': shards.get('error') if shards.get('ran') else None}


def _kind(text: str | None) -> str:
    """A problem's text without its numbers and ids, so repeats of one problem group together."""
    t = re.sub(r'\$?\d[\d,.]*', '#', text or 'unknown')
    t = re.sub(r'"(request_id|trace_id|id)"\s*:\s*"[^"]*"', '', t)
    return t[:100]


def recover_lost_orders(con, k, now: datetime) -> int:
    """An entry whose order call failed after the request left (timeout, dropped connection) may still rest
    on the exchange as a good-till-cancelled order that nothing would ever cancel, and whose fills the exit
    logic would not count as the bot's. Its deterministic client order id finds it; the row adopts it.
    Resting orders are checked for a day; a recent order (30 min) is also looked up in any state, so one
    that filled completely is adopted too (the client usually recovers these inline, see ``Kalshi._call``)."""
    lost = con.execute("SELECT id, signal_id, ticker, at, reason FROM demo_orders WHERE kind='entry' AND order_id IS NULL AND status='error' "
                       "AND at >= ?", (_iso(now - timedelta(days=1)),)).fetchall()
    if not lost:
        return 0
    try:
        resting = {o.get('client_order_id'): o for o in k.resting_orders()}
    except Exception:
        return 0
    finder = getattr(k, 'find_order', None)
    found = 0
    for r in lost:
        cid = f"lab-{r['signal_id'][:18]}"
        o = resting.get(cid)
        if not o and finder and (r['reason'] or '').startswith('order:') and r['at'] >= _iso(now - timedelta(minutes=30)):
            try:
                o = finder(cid, r['ticker'])
            except Exception:
                o = None
        if o and o.get('order_id'):
            con.execute('UPDATE demo_orders SET order_id=?, status=? WHERE id=?',
                        (o['order_id'], 'recovered: order reached the exchange, response was lost', r['id']))
            found += 1
    return found


def _deadline(r, now: datetime) -> tuple[bool, int]:
    rest = r['rest_minutes'] or REST_MINUTES
    placed = datetime.fromisoformat(r['at'])
    closes = datetime.fromisoformat(r['close_time'].replace('Z', '+00:00')) if r['close_time'] else None
    return now - placed >= timedelta(minutes=rest) or bool(closes and closes - now <= timedelta(minutes=2)), rest


def manage(con, k, now: datetime | None = None, due_only: bool = False) -> list[dict]:
    """Refresh the bot's open demo orders; cancel those resting too long or near the close. Returns fills not
    reported before. ``due_only`` touches only the orders due for cancelling (``place`` runs it first)."""
    if safety.staging():  # STAGING=1: no cancel
        return safety.skipped_list('kalshi_trader.manage')
    schema(con)
    now = now or _now()
    if not due_only:
        recover_lost_orders(con, k, now)
    for r in con.execute("SELECT * FROM demo_orders WHERE order_id IS NOT NULL AND closed_at IS NULL").fetchall():
        due, rest = _deadline(r, now)
        if due_only and not due:
            continue
        try:
            o = k.get_order(r['order_id'])
        except Exception:
            continue
        filled = float(o.get('fill_count_fp') or o.get('fill_count') or 0)
        cost = float(o.get('taker_fill_cost_dollars') or 0) + float(o.get('maker_fill_cost_dollars') or 0)
        avg = cost / filled if filled else None
        status, closed = r['status'], None
        if o.get('status') == 'resting':
            if due:
                try:
                    k.cancel(r['order_id'], r['shard'] or 0, r['ticker'])
                    try:  # contracts can fill between the read above and the cancel; the row is closed after this
                        o = k.get_order(r['order_id']) or o
                        filled = float(o.get('fill_count_fp') or o.get('fill_count') or filled)
                        cost = float(o.get('taker_fill_cost_dollars') or 0) + float(o.get('maker_fill_cost_dollars') or 0) or cost
                        avg = cost / filled if filled else None
                        status, closed = f'cancelled after {rest} min, filled {filled:g}/{r["contracts"]}', _iso(now)
                    except Exception:  # the final count is unknown: the row stays open and the next pass reads it
                        status = f'cancelled after {rest} min, filled {filled:g}/{r["contracts"]} so far (final count not read yet)'
                except Exception as e:
                    status = f'cancel failed: {str(e)[:80]}'
            else:
                status = f'resting, filled {filled:g}/{r["contracts"]}'
        else:
            status, closed = (f'filled {filled:g}/{r["contracts"]}' if filled else f'{o.get("status", "closed")}, nothing filled'), _iso(now)
        if status != r['status'] or filled != r['filled'] or closed:
            seen = _seen(now, o) if filled and (filled != r['filled'] or closed) else r['seen_at']  # after the last read
            con.execute('UPDATE demo_orders SET status=?, filled=?, avg_price=?, closed_at=?, seen_at=? WHERE id=?',
                        (status, filled, avg, closed, seen, r['id']))
    if due_only:
        return []
    changed = []
    for r in con.execute("SELECT * FROM demo_orders WHERE kind='entry' AND filled > COALESCE(reported, 0)").fetchall():
        changed.append({'ticker': r['ticker'], 'side': r['side'], 'filled': r['filled'] - (r['reported'] or 0), 'price': r['avg_price'], 'kind': r['kind']})
        con.execute('UPDATE demo_orders SET reported=filled WHERE id=?', (r['id'],))
    return changed


def withdraw(con, k, statuses: dict, now: datetime | None = None) -> list[dict]:
    """Cancel the bot's resting entry orders whose scanner may no longer trade (``paper_book.allowed`` says no: an
    EARN_FIRST scanner that is not promising, e.g. crypto_fair and asset_fair since 2026-09-26, or a failing one), before their rest
    time is up. Only orders that are both a row of ours (``demo_orders`` entry, not closed) and resting on the exchange
    under our ``lab-`` client id are cancelled. Positions and fills are never touched: filled contracts stay and settle.
    Returns one dict per cancel attempted."""
    if safety.staging():  # STAGING=1: no cancel
        return safety.skipped_list('kalshi_trader.withdraw')
    schema(con)
    now = now or _now()
    rows = [r for r in con.execute("SELECT * FROM demo_orders WHERE kind='entry' AND order_id IS NOT NULL AND closed_at IS NULL")
            if not paper_book.allowed({'scanner': r['scanner'], 'market': r['ticker']}, statuses)]
    if not rows:
        return []
    try:
        ours = {o.get('order_id'): o for o in k.resting_orders() if str(o.get('client_order_id') or '').startswith('lab-')}
    except Exception as e:  # never blocks the cycle: the orders still expire at their rest time (``manage``)
        return [{'ticker': '', 'scanner': ', '.join(sorted({r['scanner'] for r in rows})), 'order_id': None,
                 'error': f'reading resting orders: {_short(e, 100)}'}]
    out = []
    for r in rows:
        if r['order_id'] not in ours:
            continue  # not resting (``manage`` records how it ended) or not placed under our client id: leave it
        why = f"{r['scanner']} may not trade now ({statuses.get(r['scanner']) or 'no record'})"
        try:
            k.cancel(r['order_id'], r['shard'] or 0, r['ticker'])
        except Exception as e:
            con.execute('UPDATE demo_orders SET status=? WHERE id=?', (f'cancel failed: {str(e)[:80]}', r['id']))
            out.append({'ticker': r['ticker'], 'scanner': r['scanner'], 'order_id': r['order_id'], 'error': _short(e, 120)})
            continue
        filled = float(r['filled'] or 0)
        avg, closed = r['avg_price'], _iso(now)
        status = f'cancelled: {why}, filled {filled:g}/{r["contracts"]}'
        try:  # contracts can fill before the cancel lands: keep what filled (it is a position now, left to settle)
            o = k.get_order(r['order_id']) or {}
            filled = float(o.get('fill_count_fp') or o.get('fill_count') or filled)
            cost = float(o.get('taker_fill_cost_dollars') or 0) + float(o.get('maker_fill_cost_dollars') or 0)
            avg = cost / filled if filled and cost else avg
            status = f'cancelled: {why}, filled {filled:g}/{r["contracts"]}'
        except Exception:  # the final count is unknown: the row stays open and ``manage`` reads it next pass (#41)
            status, closed = f'{status} so far (final count not read yet)', None
        seen = _seen(now, o if closed else None) if filled and closed else r['seen_at']
        con.execute('UPDATE demo_orders SET status=?, filled=?, avg_price=?, closed_at=?, seen_at=? WHERE id=?',
                    (status, filled, avg, closed, seen, r['id']))
        out.append({'ticker': r['ticker'], 'scanner': r['scanner'], 'order_id': r['order_id'], 'filled': filled, 'reason': why})
    return out


def exits(con, k, public, now: datetime | None = None, statuses: dict | None = None) -> list[dict]:
    """Sell real demo positions that the market now overpays relative to their model value.

    Only positions opened by a scanner that may still trade (``paper_book.allowed`` with this cycle's ``statuses``)
    are valued and sold, and only by those scanners' models. A shadow-only scanner's bets settle: e.g. crypto_fair
    (``paper_book.EARN_FIRST`` since 2026-09-26) is the model that lost 4.1c/contract on the production holdout, and a
    model exit is that same model-vs-market call, paying the taker fee and the spread again (issue #41, AGENTS.md
    "open bets settle"). ``statuses`` None means no scanner has a record, so no earn-first scanner exits."""
    if safety.staging():  # STAGING=1: no exit order
        return safety.skipped_list('kalshi_trader.exits')
    schema(con)
    now = now or _now()
    statuses = statuses or {}
    out = []
    for p in k.positions():
        side, held = _position_side(p)
        rows = con.execute("SELECT scanner, kind, filled, split FROM demo_orders WHERE ticker=? AND side=? AND filled>0",
                           (p['ticker'], side)).fetchall()
        may = lambda r: paper_book.allowed({'scanner': r['scanner'], 'market': p['ticker']}, statuses)
        opened = sorted({r['scanner'] for r in rows if r['kind'] == 'entry' and may(r)})
        sold = sum(r['filled'] for r in rows if r['kind'] == 'exit')
        bot_net = int(sum(r['filled'] for r in rows if r['kind'] == 'entry') - sold)
        allowed_net = int(sum(r['filled'] for r in rows if r['kind'] == 'entry' and may(r)) - sold)
        # sell only what the bot bought (probes and manual contracts stay), and of that only the contracts the scanners
        # that may still trade bought: a shadow-only scanner's share of a shared position settles too
        n = min(held, bot_net, allowed_net)
        if n <= 0 or not opened:
            continue  # nothing of the bot's, or only shadow-only scanners opened it: it settles
        last_try = con.execute("SELECT at FROM demo_orders WHERE ticker=? AND side=? AND kind='exit' AND filled=0 ORDER BY at DESC LIMIT 1",
                               (p['ticker'], side)).fetchone()
        if last_try and (now - datetime.fromisoformat(last_try['at'])).total_seconds() < 600:
            continue  # an unfilled exit was tried in the last 10 minutes: don't retry every minute
        fair = paper_book.fair_value(con, p['ticker'], side, opened)
        if fair is None:
            continue
        floor = next((c / 100 for c in range(1, 100) if c / 100 - fee(c / 100) >= fair + paper_book.EXIT_EDGE), None)
        if floor is None:
            continue
        # The error names its step (#520): a failed read (``read: <e>``) sent no order, while a failed order call
        # (``order: <e>``, as entries write it) may have reached the exchange, since Kalshi._call re-raises the POST's
        # own timeout or lost connection, which reads the same as a failed read's.
        best = None  # the record's decision price (#529): the best demo bid the sale was decided on; None unread
        try:
            book = public(f"/markets/{p['ticker']}/orderbook").get('orderbook_fp') or {}
            best = max((pr for pr, _ in paper_book.bids(book, side)), default=0.0)
            if best < floor:
                continue
            shard = int(public(f"/markets/{p['ticker']}")['market'].get('exchange_index') or 0)
        except Exception as e:
            filled, o = 0.0, {'error': f'read: {_short(e, 120)}'}
        else:
            yes_price = floor if side == 'yes' else round(1 - floor, 4)  # selling NO = buying YES at no more than 1 - floor
            try:
                o = k.order(p['ticker'], 'ask' if side == 'yes' else 'bid', yes_price, n, shard, reduce_only=True)
                filled = float(o.get('fill_count') or 0)
            except Exception as e:
                filled, o = 0.0, {'error': f'order: {_short(e, 120)}'}
        seen = _seen(now, o) if filled else None  # after the IOC order answered
        split = _exit_split(rows, opened)  # the record only (#529 item 5); after the order, never raises
        con.execute("INSERT INTO demo_orders(kind,at,scanner,ticker,event,side,contracts,limit_price,order_id,status,filled,reason,closed_at,"
                    "seen_at,decision_price,split) VALUES('exit',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (_iso(now), ','.join(opened), p['ticker'], p['ticker'].rsplit('-', 1)[0], side, n, floor, o.get('order_id'),
                     f'sold {filled:g}/{n}' if filled else 'exit not filled', filled,
                     f'model value {fair:.2f}' + (f"; error: {o['error']}" if o.get('error') else ''), _iso(now), seen,
                     best, json.dumps(split) if split else None))
        out.append({'ticker': p['ticker'], 'side': side, 'contracts': n, 'filled': filled, 'floor': floor, 'fair': fair,
                    **({'error': o['error']} if o.get('error') else {})})
    return out


def _price_or_none(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _exit_split(rows, opened: list[str]) -> dict[str, float] | None:
    """An exit's per-scanner split, recorded beside the order for the ledger (#529 item 5): each scanner in ``opened``
    by its open contracts at send time, pro rata. Open contracts are what its entries filled less what earlier exits
    charged it: an exit with a recorded split charges each scanner its share; one from before this record (no split)
    is spread over the scanners it names pro rata by their entries. Equal parts when the records leave nothing open.
    A convention, not a fill fact (the exchange sells from one position): the ledger labels the allocation
    ``inferred`` and ``fills.tag`` keeps the stored owner ``a,b``. Reads ``rows`` only; None on any failure."""
    try:
        entries: dict[str, float] = {}
        for r in rows:
            if r['kind'] == 'entry' and r['scanner']:
                entries[r['scanner']] = entries.get(r['scanner'], 0.0) + float(r['filled'] or 0)
        left = dict(entries)
        for r in rows:
            if r['kind'] != 'exit':
                continue
            sold = float(r['filled'] or 0)
            try:
                recorded = json.loads(r['split']) if r['split'] else None
            except (ValueError, TypeError):
                recorded = None
            if isinstance(recorded, dict):
                for name, f in recorded.items():
                    if name in left:
                        left[name] -= sold * float(f)
            else:
                names = [x for x in str(r['scanner'] or '').split(',') if x in entries]
                base = sum(entries[x] for x in names)
                for name in names:
                    left[name] -= sold * (entries[name] / base if base > 0 else 1 / len(names))
        weights = {name: max(left.get(name, 0.0), 0.0) for name in opened}
        total = sum(weights.values())
        if not opened:
            return None
        return {name: (w / total if total > 0 else 1 / len(opened)) for name, w in weights.items()}
    except Exception:
        return None


def mark_price(side: str, market: dict | None) -> float | None:
    """What one contract of ``side`` is worth now: the mid of the production market's YES bid and ask (NO: 1 - mid).
    None without a two-sided quote (no bid, no ask, or a crossed book): an empty side is not a price.
    Issue #76: the mark was the demo market's exit price, and the demo book is thin (2026-09-26: the payrolls bet
    KXPAYROLLS-26SEP-T100000 had a demo YES bid of 6c while production quoted 40c/43c), so the 45 contracts showed a
    value of $2.70 and P&L of -$14.85 when the market valued them at about $18."""
    try:
        bid, ask = float((market or {}).get('yes_bid_dollars') or 0), float((market or {}).get('yes_ask_dollars') or 0)
    except (TypeError, ValueError):
        return None
    if not 0 < bid <= ask < 1:
        return None
    mid = (bid + ask) / 2
    return round(mid if side == 'yes' else 1 - mid, 4)


def account_view(con, k, public, prod=None) -> dict:
    """The real demo account for the terminal, with names from the demo market and marks from production.

    * A position's state (open, awaiting result, settling) and name come from the demo market, the one that settles it.
      Its ``mark`` is the production mid (``mark_price``; ``prod`` reads a production market path): the demo book is too
      thin to price anything. A decided market is worth $1 or $0. Without a two-sided production quote, or when the
      production read fails, ``mark``, ``value`` and ``pnl`` are null.
    * ``balance`` is the demo client's (``Kalshi.balance``, whose ``total_usd`` is cash) plus the account's value by one
      definition, which the header chip (``totals.kalshi_demo.balance``) and the /api/equity?venue=kalshi series both use:
      ``equity_usd`` = ``cash_usd`` (the shards) + ``positions_value_usd`` (the positions at their marks; one without a
      mark counts at its cost). Kalshi's own ``portfolio_value`` is not served here: the demo API returns it stale (0)
      on about one read in eight. ``confirmed`` is False when the demo API's balance or positions reads did not agree
      (``Kalshi.balance``, ``Kalshi.positions``), or when no positions came back while the bot holds contracts on an
      open market (``positions_trusted``); the series records confirmed reads only.
    * ``entry_gate``: would ``place`` size entries on these reads (``entry_gate``, the same rule; ``confirmed`` is its
      negation), with ``since`` (``track_gate``): ``{blocked, cause, bets: [{ticker, close_time}], reason, since}``.
      Judged every run, signals or not, so ops/jobs/alerts.py can tell how long entries have been closed (#465)."""
    schema(con)
    now = _now()
    bal = k.balance()
    positions = []
    raw = k.positions()
    gate = entry_gate(con, k, bal, raw, now)  # reads only; its start is written last, after the network reads
    trusted = not gate['blocked']
    for p in raw:
        side, n = _position_side(p)
        cost = float(p.get('market_exposure_dollars') or 0)
        mark, state = None, 'open'
        try:
            m = public(f"/markets/{p['ticker']}")['market']
            kalshi_names.remember(con, m)
            close_time = m.get('close_time')
            if m.get('result') in ('yes', 'no'):  # decided: worth $1 or $0, whatever the empty book says
                mark, state = (1.0 if m['result'] == side else 0.0), 'settling'
            elif m.get('status') not in (None, 'active', 'open'):  # trading closed, result not out: no mark yet
                state = 'awaiting result'
            elif prod is not None:
                try:
                    mark = mark_price(side, prod(f"/markets/{p['ticker']}")['market'])
                except Exception:
                    mark = None
        except Exception:
            close_time = None
        value = n * mark if mark is not None else None
        positions.append({'ticker': p['ticker'], 'name': kalshi_names.name(con, p['ticker']), 'side': side.upper(), 'contracts': n,
                          'avg_price': cost / n if n else None, 'cost': cost, 'mark': mark, 'value': value,
                          'pnl': value - cost if value is not None else None, 'realized_pnl': float(p.get('realized_pnl_dollars') or 0),
                          'fees': float(p.get('fees_paid_dollars') or 0), 'close_time': close_time, 'state': state})
    cash = float(bal.get('total_usd') or 0)
    held = round(sum(p['value'] if p['value'] is not None else p['cost'] for p in positions), 4)
    bal = {**{key: v for key, v in bal.items() if key != 'portfolio_value_usd'},  # Kalshi's own figure: stale on 1 read in 8
           'cash_usd': cash, 'positions_value_usd': held, 'equity_usd': round(cash + held, 4),
           'confirmed': bool(bal.get('confirmed', True)) and trusted}
    rest = {r['order_id']: r['rest_minutes'] or REST_MINUTES for r in con.execute(
        "SELECT order_id, rest_minutes FROM demo_orders WHERE order_id IS NOT NULL AND closed_at IS NULL")}
    resting = [{'order_id': o['order_id'], 'ticker': o['ticker'], 'name': kalshi_names.name(con, o['ticker']),
                'side': (o.get('outcome_side') or o.get('side') or '').upper(),
                'price': float(o.get('yes_price_dollars') or 0) if (o.get('outcome_side') or o.get('side')) == 'yes' else float(o.get('no_price_dollars') or 0),
                'remaining': float(o.get('remaining_count_fp') or 0), 'placed_at': o.get('created_time'),
                'source': 'bot' if (o.get('client_order_id') or '').startswith('lab-') else 'other',
                **({'rest_minutes': rest[o['order_id']]} if o['order_id'] in rest else {})} for o in k.resting_orders()]
    fills = [{'ticker': f['ticker'], 'name': kalshi_names.name(con, f['ticker']), 'side': (f.get('outcome_side') or f.get('side') or '').upper(),
              'action': f.get('action'), 'count': float(f.get('count_fp') or 0),
              'price': float(f.get('yes_price_dollars') if (f.get('outcome_side') or f.get('side')) == 'yes' else f.get('no_price_dollars') or 0),
              'fee': float(f.get('fee_cost') or 0), 'created_time': f.get('created_time'), 'is_taker': f.get('is_taker')} for f in k.fills(20)]
    return {'env': 'demo', 'at': _iso(_now()), 'balance': bal, 'positions': positions, 'resting_orders': resting, 'recent_fills': fills,
            'entry_gate': track_gate(con, gate, now)}


def orders_view(con, limit: int = 40) -> dict:
    schema(con)
    rows = [dict(r) for r in con.execute('SELECT * FROM demo_orders ORDER BY at DESC, id DESC LIMIT ?', (limit,))]
    for r in rows:
        r['name'] = kalshi_names.name(con, r['ticker'])
        r['checks'] = _loads(r.get('checks'))  # the entry's receipt (``order_checks``); None on rows written before it
    counts = con.execute("SELECT COUNT(*) n, SUM(filled>0) filled, SUM(status='skipped') skipped FROM demo_orders WHERE kind='entry'").fetchone()
    return {'mode': 'demo', 'orders': rows, 'sent': (counts['n'] or 0) - (counts['skipped'] or 0), 'with_fills': counts['filled'] or 0,
            'fill_rate_label': NOT_EVIDENCE, 'limits': {'per_order': MAX_ORDER, 'per_event': MAX_EVENT, 'open': MAX_OPEN, 'kelly': KELLY},
            'last_cycle': _state(con, 'last_cycle'), 'rebalance': _state(con, 'rebalance'),
            'rules': f'real orders on the Kalshi demo account: quarter-Kelly, ≤{MAX_ORDER:.0%} of the account per order, '
                     f'≤{MAX_EVENT:.0%} per event, ≤{MAX_OPEN:.0%} open (resting orders count in full), largest edge first; '
                     f'takes the demo ask when it is +EV after the taker fee, else bids 1c over the demo bid, never above '
                     f'model value − fee − 1c; size ≤ the demo depth; rests {FAST_REST_MINUTES} min (crypto) or {REST_MINUTES} min; '
                     f'no entry when the demo book shows no bid on the order\'s side (it would rest against nothing); '
                     f'no entry on an AI forecast stored with review flags or past its review date (its bets still exit); '
                     f'exits when the demo bid beats model value + fee + 1c (scanners that may still trade only; '
                     f'shadow-only scanners\' bets settle); no order when the demo account\'s reads disagree or leave one of '
                     f'the bot\'s bets unaccounted for. Known limit: after a demo account reset or an exit the bot did not '
                     f'record, new entries wait until that bet\'s market closes (the skip names the bet and its close time; '
                     f'an alert opens past 2 h)'}


_LOGGED: dict[str, list] = {}  # problem kind -> [last logged (epoch seconds), repeats since]
NO_DEMO_BID = 'no demo bid'  # an entry that would rest against an empty demo book is not sent (``entry_price`` ``empty``)
QUIET_SKIPS = ('edge too small', 'no edge after', NO_DEMO_BID)  # the normal outcomes: in the table, not the log
NOT_EVIDENCE = 'demo book, not evidence'  # the demo fill rate measures Kalshi's synthetic demo book, never the signals


def _due_to_log(key: str, now_ts: float, count: int = 1) -> int | None:
    """None while an identical problem was logged within LOG_EVERY_MINUTES (the repeat is counted); else the
    number of repeats suppressed since it was last logged."""
    last = _LOGGED.get(key)
    if last and now_ts - last[0] < LOG_EVERY_MINUTES * 60:
        last[1] += count
        return None
    _LOGGED[key] = [now_ts, 0]
    return last[1] if last else 0


def log(placed: list[dict], fills: list[dict], exited: list[dict], con, now_ts: float | None = None,
        withdrawn: list[dict] | None = None) -> None:
    done = [w for w in withdrawn or [] if not w.get('error')]
    if done:
        activity.log('trader', f"Kalshi demo: cancelled {len(done)} resting order{'s' if len(done) != 1 else ''} of scanners that may not "
                               f"trade now ({', '.join(sorted({w['scanner'] for w in done}))}); filled contracts stay and settle",
                     venue='kalshi_demo', symbols=[w['ticker'] for w in done])
    sent = [r for r in placed if r['order_id']]
    if sent:
        activity.log('trade', 'Kalshi demo orders: ' + '; '.join(
            f"buy {r['contracts']} {r['side'].upper()} {kalshi_names.name(con, r['ticker'])} @ ≤{r['limit_price']:.2f} ({r['status']})"
            for r in sent[:5]) + (f' (+{len(sent) - 5} more)' if len(sent) > 5 else ''), venue='kalshi_demo',
            symbols=[r['ticker'] for r in sent])
    for f in fills:
        activity.log('trade', f"Kalshi demo fill: {f['filled']:g} {f['side'].upper()} {kalshi_names.name(con, f['ticker'])}"
                              + (f" @ {f['price']:.2f}" if f.get('price') else ''), venue='kalshi_demo', symbols=[f['ticker']])
    for e in exited:
        activity.log('trade', f"Kalshi demo exit: sell {e['contracts']} {e['side'].upper()} {kalshi_names.name(con, e['ticker'])} "
                              f"at ≥{e['floor']:.2f} (model value {e['fair']:.2f}): filled {e['filled']:g}", venue='kalshi_demo',
                     symbols=[e['ticker']])
    now_ts = time.time() if now_ts is None else now_ts
    summary =_state(con, 'last_cycle') if placed else None
    for t in (summary or {}).get('transfers') or []:
        activity.log('trader',f"Kalshi demo: moved ${t['amount']:.2f} of collateral from shard {t['from']} to shard {t['to']} "
                              '(proactive rebalance toward where recent signals trade)'
                              + (f"; the full ${t['reduced_from']:.2f} was rejected ({t.get('rejected')})" if t.get('reduced_from') else ''),
                     venue='kalshi_demo')
    # Problems: one line per kind of problem, at most every LOG_EVERY_MINUTES, with how often it repeated meanwhile.
    problems: dict[str, tuple[str, str, int]] = {}
    for r in placed:
        if r.get('reason') and (r['status'] == 'error' or (r['status'] == 'skipped' and not r['reason'].startswith(QUIET_SKIPS))):
            key = f"{r['status']}:{_kind(r['reason'])}"
            level, text, n = problems.get(key, ('error' if r['status'] == 'error' else 'trader', r['reason'], 0))
            problems[key] = (level, text, n + 1)
    for w in withdrawn or []:
        if w.get('error'):
            key = f"withdraw:{_kind(w['error'])}"
            problems[key] = ('error', f"cancel of a withdrawn order failed: {w['error']}", problems.get(key, ('', '', 0))[2] + 1)
    for e in exited:
        if e.get('error'):
            key = f"exit:{_kind(e['error'])}"
            problems[key] = ('error', f"exit failed: {e['error']}", problems.get(key, ('', '', 0))[2] + 1)  # read: or order:
    if summary and summary.get('transfer_error'):
        key = f"transfer:{_kind(summary['transfer_error'])}"
        problems.setdefault(key, ('error', summary['transfer_error'], 1))
    for key, (level, text, n) in problems.items():
        suppressed = _due_to_log(key, now_ts, n)
        if suppressed is None:
            continue
        head = (f"Kalshi demo: skipped {n} signal{'s' if n != 1 else ''}: {text}" if key.startswith('skipped:') else
                f"Kalshi demo: {text}" + (f' (×{n} this cycle)' if n > 1 else ''))
        activity.log(level, head + (f'; repeated {suppressed}× since last reported' if suppressed else ''), venue='kalshi_demo')


# ------------------------------------------------------------------ the ladder report (read-only, #2621)

_EXPOSURE_DETAIL = re.compile(r'\$(\d+(?:\.\d+)?) of \$(\d+(?:\.\d+)?) at risk')
_WANTS = re.compile(r'quarter-Kelly wants \$(\d+(?:\.\d+)?)')


def _entry_outcome(row: dict) -> str:
    """Which rung decided an entry row: the withheld or unchecked rung of its receipt, ``sent`` when it went out, or
    ``no_receipt`` (a row written before receipts, or one whose receipt failed)."""
    checks = _loads(row.get('checks'))
    ladder = (checks or {}).get('ladder') or []
    for rung in ladder:
        if rung.get('status') in ('withheld', 'unchecked'):
            return rung['name'] if rung['status'] == 'withheld' else f"{rung['name']} (read failed)"
    if ladder and ladder[0].get('name') != 'receipt' and int(row.get('contracts') or 0) > 0:
        return 'sent'
    return 'no_receipt'


def ladder_report(con, days: int = 14, now: datetime | None = None) -> dict:
    """Which ``KALSHI_LADDER`` rung held the demo entries of the last ``days`` days, read from each entry's receipt
    (``demo_orders.checks``); read-only, no venue call. ``withheld`` counts per rung (and per scanner), ``sent`` the
    entries that cleared every rung. ``size_rule`` says how often an order's size was set by ``MAX_ORDER`` (quarter-Kelly
    asked for at least the 2% cap, so the cap set it) and ``at_risk`` the share of demo equity at risk the sized entries
    saw (from their ``risk_limit`` receipt: ``$at risk of $MAX_OPEN x equity``). The owner question it answers (ADR 0026,
    plan 2026-11-13 part B): would raising ``MAX_ORDER``/``MAX_EVENT``/``MAX_OPEN`` send more demo orders?"""
    schema(con)
    now = now or _now()
    since = _iso(now - timedelta(days=days))[:19]
    rows = [dict(r) for r in con.execute(
        "SELECT at, scanner, contracts, status, checks FROM demo_orders WHERE kind='entry' AND substr(at, 1, 19) >= ? "
        'ORDER BY at', (since,))]
    by_rung: dict[str, int] = {}
    by_scanner: dict[str, dict[str, int]] = {}
    shares, capped, sized = [], 0, 0
    for r in rows:
        outcome = _entry_outcome(r)
        by_rung[outcome] = by_rung.get(outcome, 0) + 1
        scanner = by_scanner.setdefault(r['scanner'] or '?', {})
        scanner[outcome] = scanner.get(outcome, 0) + 1
        ladder = {x['name']: x for x in ((_loads(r.get('checks')) or {}).get('ladder') or [])}
        risk = _EXPOSURE_DETAIL.search(str((ladder.get('risk_limit') or {}).get('detail') or ''))
        if not risk or float(risk.group(2)) <= 0:
            continue
        equity = float(risk.group(2)) / MAX_OPEN
        shares.append(float(risk.group(1)) / equity)
        wants = _WANTS.search(str((ladder.get('edge') or {}).get('detail') or ''))
        if wants and outcome == 'sent':
            sized += 1
            capped += float(wants.group(1)) >= equity * MAX_ORDER - 1.0  # the receipt rounds to whole dollars
    limits = {'risk_limit': 'MAX_OPEN', 'event_limit': 'MAX_EVENT'}
    held_by_limits = sum(by_rung.get(k, 0) for k in limits)
    return {'days': days, 'since': since, 'as_of': _iso(now), 'entries': len(rows), 'sent': by_rung.get('sent', 0),
            'withheld': {k: v for k, v in by_rung.items() if k != 'sent'},
            'by_scanner': by_scanner, 'held_by_limits': held_by_limits,
            'size_rule': {'sent_with_receipt': sized, 'set_by_max_order': capped},
            'at_risk': ({'readings': len(shares), 'max': round(max(shares), 4), 'last': round(shares[-1], 4)} if shares else
                        {'readings': 0, 'max': None, 'last': None}),
            'limits': {'MAX_ORDER': MAX_ORDER, 'MAX_EVENT': MAX_EVENT, 'MAX_OPEN': MAX_OPEN, 'KELLY': KELLY},
            'source': 'demo_orders.checks (each entry receipt, KALSHI_LADDER order); no venue call'}


def format_ladder_report(rep: dict) -> str:
    lines = [f"Kalshi demo entries, last {rep['days']} days (since {rep['since']} UTC): {rep['entries']} entries, "
             f"{rep['sent']} sent."]
    for rung in (*KALSHI_LADDER, *sorted(k for k in rep['withheld'] if k not in KALSHI_LADDER)):
        if rep['withheld'].get(rung):
            lines.append(f"  withheld at {rung}: {rep['withheld'][rung]}")
    lines.append(f"  held by a limit (MAX_OPEN risk_limit, MAX_EVENT event_limit): {rep['held_by_limits']}")
    s = rep['size_rule']
    lines.append(f"  sized by MAX_ORDER ({rep['limits']['MAX_ORDER']:.0%}): {s['set_by_max_order']} of {s['sent_with_receipt']} sent")
    a = rep['at_risk']
    if a['readings']:
        lines.append(f"  share of demo equity at risk: max {a['max']:.1%}, last {a['last']:.1%} (limit {rep['limits']['MAX_OPEN']:.0%})")
    for scanner, counts in sorted(rep['by_scanner'].items()):
        lines.append(f"  {scanner}: " + ', '.join(f'{k} {v}' for k, v in sorted(counts.items())))
    return '\n'.join(lines)


def main(argv=None) -> int:
    """``--ladder-report``: which rung of KALSHI_LADDER held the demo entries (read-only; prints, sends nothing)."""
    import argparse
    import sqlite3
    ap = argparse.ArgumentParser(prog='python -m lab.predmarkets.kalshi_trader', description=main.__doc__)
    ap.add_argument('--ladder-report', action='store_true', required=True)
    ap.add_argument('--days', type=int, default=14)
    ap.add_argument('--db', help="a scanners.sqlite file (default: this machine's lab.scanners.engine.DB), opened read-only")
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    if a.days < 1:
        ap.error('--days must be at least 1')
    from lab.scanners import engine
    con = sqlite3.connect(f"file:{a.db or engine.DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rep = ladder_report(con, a.days)
    finally:
        con.close()
    print(json.dumps(rep, indent=1) if a.json else format_ladder_report(rep))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

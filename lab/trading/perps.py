"""Perpetual futures on OKX demo (USDT-margined swaps): the delta hedge of the Kalshi demo crypto bets and the
crypto-trend mirror, netted into one order per coin.

The venue is configurable: ``PERPS_VENUE`` = ``okx`` (default, the venue this was built and checked on) or ``bybit``
(Bybit demo, wired through the same ccxt adapter, not traded yet). Each venue has its own kill switch
(``OKX_PERPS_TRADE``, ``BYBIT_PERPS_TRADE``), payload label (``okx_demo``, ``bybit_demo``) and quote/fill logs
(``<venue>_perps_orders.jsonl`` / ``_fills.jsonl``); ``VENUES`` holds the differences. Switching ``PERPS_VENUE`` does
not move or close positions on the old venue (no cross-venue unwind is built): flatten it before switching.
The notes below describe OKX; Bybit differs where ``VENUES`` says so (1-coin contracts rounded to the lot, cross
margin set at the account level).

User decision (2026-09-25): perps moved from Kalshi demo perps to OKX demo. Kalshi demo perps are synthetic
microstructure (bots trading 1-contract lots across a ~0.57% spread, trade-to-trade noise ~40x Coinbase, funding
~84x production), so nothing is sized or judged on them any more; ``lab.predmarkets.kalshi_perps`` only flattens what is left
there (``kalshi_perps.unwind_cycle``) and is then no longer traded. OKX demo quotes are mainnet-like (BTC-USDT-SWAP
about 0.1 wide), but demo fills are still not evidence of an edge: every fill is logged next to the OKX mid
(``fills_log``), so slippage is measured, not assumed, and is handed (observe-only, queued) to the mainnet fill record
``lab.marketdata.fills``, which measures it against the venue's MAINNET mid.

What each coin's perp position is for (target coins = mirror - exposure):
* exposure: the coin delta of the bot's Kalshi demo crypto bets (``kalshi_perps.target_hedges``, the scanner's own
  model; contracts within 15 minutes of settlement are excluded). The hedge adds no edge; it removes the coin's
  price noise from the crypto scanner's results.
* mirror: the live Alpaca crypto sleeves' coin weights (``kalshi_perps.mirror_weights``: each sleeve's share of the
  Alpaca account) times the perps equity budget, so each sleeve rides here at its Alpaca allocation (a killed
  sleeve drops out). ``PERPS_MIRROR=0`` (or the old ``KALSHI_PERPS_MIRROR=0``) turns the mirror off. A coin whose
  OKX funding, averaged over the last 9 intervals and scaled to 8 hours, costs our side more than
  ``FUNDING_GUARD`` is dropped from the mirror; it comes back only below ``FUNDING_REENTER`` (hysteresis). A coin whose
  funding cannot be read this cycle (a failed read, or an empty history: nothing to guard with) is not opened by the
  mirror; if it is already held, its mirror part stays at the last target computed with funding read, for up to
  ``FUNDING_TTL`` (then it is dropped), so a read failure does not flatten and re-buy it. Only the mirror part is
  kept: the hedge of the Kalshi bets keeps trading, including its unwind before settlement (``_keep_last_mirror``).

Sizing:
* equity budget = min(OKX demo USDT equity, ``PERPS_BUDGET_USD``, default $1,000). The demo account holds about
  $103k of play money (level 2 "Spot and futures", single-currency margin: only its USDT, about $5k, margins
  USDT swaps). Sizing on the whole account would carry the sleeves at many times their Alpaca dollars; the budget
  keeps the perps book the size the Alpaca allocation logic assumes.
* gross cap: the sum of |target notional| over all coins is at most ``EQUITY_CAP`` (1x) of the budget; targets are
  scaled down pro rata, after reserving the notional of any coin held in place this cycle.
* reserves squeeze the mirror, never the hedge (deploy review a8f2eff item 2): the notional of a position this job
  cannot trade (a delisted or inactive instrument, or a position that is not a USDT swap, at the venue's own notional)
  and of a held coin without a book this cycle (at its mark; the whole cap without any price) is reserved against the
  MIRROR part only (``mirror_scale``). For known reserves, the hedge part keeps the scale it has without the reserve, so a
  delisted coin at the whole cap no longer flattens the Kalshi-bet hedges; the mirror is cut (reduce-only) to what
  fits, down to 0. Gross can then exceed the cap by the hedges alone; the mirror never adds to that.
  A position without a usable notional, or a listed held coin without a usable book or fallback price, is not
  guessed at: while it is there only orders that reduce a position go out (nothing opens, grows or flips; unwinds
  and sleeve cuts still do, and an order that would flip the position is clipped to close it). Unknown outside
  notional and missing held prices each log an alert once per outage episode.
* the cap binds on holdings too (deploy review a8f2eff item 3): ``BAND`` lets a coin sit up to 30% above its target
  without trading, so held gross could reach ~1.3x the budget. When the gross after this cycle's orders (plus the
  reserves) is over the cap, coins held above their target get reduce-only orders down to the target, largest excess
  first, until it fits (``_held_gross_cuts``). Never below the target, so a hedge is never cut below what the plan
  wants.
* an increase never counts on a reduction filling (issue #3546): every order is a resting maker, so this cycle's
  reductions may not fill before its increases. Reductions go out as planned; the orders that open or grow |position|
  share at most the cap left if none of them fills, ``EQUITY_CAP`` x budget - reserves - sum |held| x mid (current
  held gross, not planned gross), pro rata (``_increase_cuts``). The Kalshi-bet hedge part of an increase is exempt,
  as from a reserve. The rest goes out in later cycles, once the reductions have filled; no target changes, and with
  no reduction pending held gross plus the increases is the planned gross, so nothing changes at steady state.
* contracts = coins / ``ctVal`` (the instrument's contract value), whole contracts, truncated toward zero so the
  cap is never exceeded. A flatten (target 0) closes the whole position, fractional remainder included.
  ``PERPS_WHOLE_CONTRACTS=0`` rounds to the instrument's own lot instead (0.01 contract on the majors).
  Whole contracts are coarse against a $1,000 budget: on 2026-09-25 one contract was about $840 (BTC, 0.01 BTC),
  $270 (ETH, 0.1 ETH), $120 (SOL, 1 SOL), $160 (XRP, 100 XRP), $100 (DOGE, 1,000 DOGE), so the mirror's
  ~5% per coin ($50-60) rounds to nothing and only a Kalshi bet exposure of about one contract or more trades.
* a coin trades only when the gap is worth at least ``MIN_NOTIONAL`` and at least ``BAND`` of the target, or when
  it is being flattened.

Execution: post-only limit orders at the touch (a buy joins the best bid, a sell the best ask; OKX rejects a
post-only order that would take), cross margin, net position mode, leverage set explicitly per instrument
(``PERPS_LEVERAGE``, 1 or 2, default 2) before its first order in a process. Each cycle first cancels our resting
orders (client id prefix ``lab``) and then quotes again, so at most one of our orders rests per coin.

Safety:
* env ``demo`` only: ``OkxPerps`` refuses any other venue or env, and the ccxt adapter refuses orders, cancels and
  leverage changes unless the client carries OKX's ``x-simulated-trading: 1`` header.
* the account must be level 2+ in net position mode, or the cycle refuses to plan.
* kill switch ``OKX_PERPS_TRADE`` (default ``0``) plus ``LAB_LIVE_EXECUTE``; while ``KALSHI_PERPS_TRADE=1`` (the
  rollback to Kalshi perps) OKX does not trade either, so the bets are never hedged twice. With ``LAB_LIVE_EXECUTE`` on
  and the venue not trading, the cycle is cancel-only: it withdraws our own resting quotes (client id prefix) so a
  quote left from before the switch went off cannot fill, then plans; it places nothing and sets no leverage
  (``cancels`` {sent, failed} in the result). ``LAB_LIVE_EXECUTE`` off or ``STAGING=1``: nothing is sent, no cancel.
  The cancels run before the account checks and reads that can end the cycle (config, exposure, instruments, balance).
* dry run: ``python -m lab.trading.perps`` prints the planned orders and sends nothing.
* a placement whose response is lost and whose lookup finds nothing raises ``OrderStateUnknown``; that coin gets no
  new order until the order is found by its client id (and cancelled if still resting) or ``UNKNOWN_TTL`` passes.
* OKX acknowledges a cancel before it takes effect, so a cancelled quote can still fill after the ack. After sending
  its cancels the cycle reads our open orders again; a coin whose cancelled order is still listed (or all of them, when
  that read fails) gets no order this cycle, so nothing is sized on a position that may still change.
* a held-back coin (its cancel failed or is not confirmed, or an order's placement state is unknown) reserves in the
  cap what its resting orders of ours could still add if they fill (``plan(resting=)``; when the confirming read fails,
  every order a cancel was sent for counts); an order of unknown size permits only reducing orders that cycle.
* a reducing order goes out reduce-only; a venue that refuses reduce-only gets that order withheld (an ``error:`` row),
  never re-sent without it, and an ``error`` event in the activity log every ``REFUSED_RELOG`` while it lasts, so a
  lasting refusal opens the ``activity-errors`` alert issue (ops/jobs/alerts.py; #3546).
* a full page of open orders (``PageFull``: the list may be incomplete) still cancels the orders of ours it lists
  (when ``LAB_LIVE_EXECUTE`` is on, the switch on or off), then the cycle raises: nothing is placed or sized on a
  list that may be partial, and the job reads failed (#3546).
* per-process state (leverage set, unknown orders) is kept per venue.
* post-restore entry fence (#467): the mirror follows the journal's sleeve weights, so a restored journal could open
  positions from stale state. While ``lab.trading.live.restore_fence`` reports a fence (the marker the Alpaca trader reads; an
  unreadable marker, or a failed read, counts as one) only orders that bring a position closer to zero go out, the
  ``no_increase`` rule of ``plan``: nothing opens, grows or flips (a flip is clipped to close), while cancels, settle
  unwinds, sleeve cuts and kills still go out. The send loop also holds any planned row without ``reduce_only``. The
  cycle reports ``restore_fence`` {reason, error, rule, withheld}. Targets are planned as without it.

Costs: the venue's base-tier perp fees in ``lab.venues.ccxt_venue.EXCHANGES`` (read on ``FEES_AS_OF``); funding every 8 h on
the major coins. Funding PAID or RECEIVED: with ``PERPS_FUNDING_READ=1`` (default off; ``0`` is the rollback) each cycle,
after its orders and at most hourly, reads the venue's funding payments (``record_funding``, one private GET) into
``<venue>_perps_funding.jsonl`` and its status into ``<venue>_perps_funding_status.json``; the Journal adds them to each
perps round trip's net (``lab.desk.pnl_calendar.add_funding``). Off or failed, the Journal says "not read", never zero.
Each quote's ``reason`` (``order_reason``) says why it went out; the Journal reads it as the close reason.
"""
from __future__ import annotations

import json
import math
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.trading import safety
from lab.predmarkets import kalshi_perps
from lab.paths import DATA_LIVE

ENV = 'demo'
SETTLE = 'USDT'
# The perps venue is configurable (``PERPS_VENUE``, default okx): each entry is a ccxt venue in ``lab.venues`` with a
# demo env. ``venue``: the label in payloads and logs; ``switch``: that venue's own kill switch (default off);
# ``whole``: the default for whole contracts (an OKX contract is ctVal coins, e.g. 0.01 BTC; a Bybit linear contract
# is 1 coin, so Bybit rounds to its lot, 0.001 BTC); ``order_params``: extras on every order (OKX takes the margin
# mode per order; Bybit's unified account is cross at the account level, checked in ``account_info``).
VENUES = {
    'okx': {'name': 'OKX', 'venue': 'okx_demo', 'switch': 'OKX_PERPS_TRADE', 'whole': True, 'ticker': '{coin}-USDT-SWAP',
            'order_params': {'marginMode': 'cross'}},
    'bybit': {'name': 'Bybit', 'venue': 'bybit_demo', 'switch': 'BYBIT_PERPS_TRADE', 'whole': False, 'ticker': '{coin}USDT',
              'order_params': {}},
}
DEFAULT_VENUE = 'okx'
VENUE = VENUES[DEFAULT_VENUE]['venue']  # the default venue's label ('okx_demo')
MIN_NOTIONAL = kalshi_perps.MIN_NOTIONAL  # dollars of gap before a trade is worth it
BAND = kalshi_perps.BAND                  # re-trade only when the gap exceeds 30% of the target
STOP_MINUTES = kalshi_perps.STOP_MINUTES  # bets this close to settlement are not hedged
EQUITY_CAP = 1.0                          # gross perps notional <= this multiple of the equity budget
BUDGET_DEFAULT = 1000.0
LEVERAGE_DEFAULT = 2
LEVERAGE_RANGE = (1, 2)
FUNDING_GUARD = kalshi_perps.FUNDING_GUARD      # per 8 hours: leave the mirror above this
FUNDING_REENTER = kalshi_perps.FUNDING_REENTER  # and come back only below this
CLIENT_PREFIX = 'lab'
UNKNOWN_TTL = 30 * 60   # seconds an unresolved order blocks its coin
CONFIG_TTL = 3600
FUNDING_TTL = 3600
# Funding PAYMENTS (not rates): read at most once per FUNDING_READ_EVERY seconds per venue with PERPS_FUNDING_READ=1
# (default off: the Journal then says "not read"). The first read reaches back FUNDING_LOOKBACK seconds; a page of
# FUNDING_PAGE rows may hide older ones, so coverage then starts at the oldest row returned.
FUNDING_READ_EVERY = 3600
FUNDING_LOOKBACK = 35 * 86400
FUNDING_PAGE = 100
FUNDING_SCAN = 20000
BET_PRODUCTS = frozenset(kalshi_perps.SERIES_PRODUCT.values())
# While the post-restore entry fence stands (``_restore_fence``, #467): the held rows' status and the report's rule.
FENCE_HOLD = 'restore fence: only reducing orders until it clears'
FENCE_RULE = ('state was restored from a backup (lab.trading.live.restore_fence): only perps orders that bring a position closer '
              'to zero go out until the fence clears; nothing opens, grows or flips')
# Instrument map: product 'X-USD' (the sleeves' and the scanner's name) -> ccxt 'X/USDT:USDT' (OKX 'X-USDT-SWAP',
# Bybit 'XUSDT'), for every coin the venue's demo lists as an active USDT-margined perpetual (``DemoPerps.instruments``).
# On 2026-09-25 the crypto sleeves' coins without one on OKX are reported in ``mirror_skipped`` as "not listed on OKX
# demo" (some list under another name or a 1000x contract; those are not mapped).
LIVE_DIR = Path(os.environ.get('LAB_LIVE_DIR', DATA_LIVE))


def venue_id() -> str:
    """``PERPS_VENUE`` (okx or bybit; default okx). An unknown value is returned as is and refused by ``cycle``."""
    return (os.environ.get('PERPS_VENUE') or DEFAULT_VENUE).strip().lower()


def label(vid: str | None = None) -> str:
    """The payload label of a perps venue: 'okx_demo', 'bybit_demo'."""
    vid = vid or venue_id()
    return VENUES[vid]['venue'] if vid in VENUES else f'{vid}_demo'


def evidence_label(vid: str | None = None) -> str:
    vid = vid or venue_id()
    return f"{VENUES.get(vid, {}).get('name', vid)} demo: demo fills, not evidence of an edge"


def display(venue_label: str | None) -> str:
    """'okx_demo' -> 'OKX demo' (for activity lines and the plan)."""
    spec = next((v for v in VENUES.values() if v['venue'] == venue_label), None)
    return f"{spec['name']} demo" if spec else str(venue_label or 'perps')


def orders_log(vid: str | None = None) -> Path:
    return LIVE_DIR / f'{vid or venue_id()}_perps_orders.jsonl'


def fills_log(vid: str | None = None) -> Path:
    return LIVE_DIR / f'{vid or venue_id()}_perps_fills.jsonl'


def funding_log(vid: str | None = None) -> Path:
    return LIVE_DIR / f'{vid or venue_id()}_perps_funding.jsonl'


def funding_status_path(vid: str | None = None) -> Path:
    return LIVE_DIR / f'{vid or venue_id()}_perps_funding_status.json'


LABEL = evidence_label(DEFAULT_VENUE)


def limits() -> dict:
    """``hedge.limits`` (same keys as before the move to OKX)."""
    return {'band': BAND, 'min_notional': MIN_NOTIONAL, 'stop_before_settle_min': STOP_MINUTES, 'equity_cap': EQUITY_CAP}


def budget_setting() -> float:
    try:
        v = float(os.environ.get('PERPS_BUDGET_USD', BUDGET_DEFAULT))
    except ValueError:
        return BUDGET_DEFAULT
    return v if v > 0 and math.isfinite(v) else BUDGET_DEFAULT


def leverage_setting() -> int:
    try:
        v = int(os.environ.get('PERPS_LEVERAGE', LEVERAGE_DEFAULT))
    except ValueError:
        return LEVERAGE_DEFAULT
    return max(LEVERAGE_RANGE[0], min(LEVERAGE_RANGE[1], v))


def trading_enabled(vid: str | None = None) -> bool:
    """The venue's own kill switch (``OKX_PERPS_TRADE``, ``BYBIT_PERPS_TRADE``), default off until risk approves; the
    owner flips it in ``terraform/production.tfvars``."""
    spec = VENUES.get(vid or venue_id())
    return bool(spec) and os.environ.get(spec['switch'], '0') == '1'


def whole_contracts(vid: str | None = None) -> bool:
    """``PERPS_WHOLE_CONTRACTS`` when set, else the venue's default (OKX whole contracts, Bybit its lot)."""
    env = os.environ.get('PERPS_WHOLE_CONTRACTS')
    if env is not None and env.strip() != '':
        return env != '0'
    return VENUES.get(vid or venue_id(), {}).get('whole', True)


def mirror_enabled() -> bool:
    return os.environ.get('PERPS_MIRROR', os.environ.get('KALSHI_PERPS_MIRROR', '1')) == '1'


def symbol_of(product: str) -> str:
    """'BTC-USD' -> 'BTC/USDT:USDT' (ccxt's symbol for OKX's BTC-USDT-SWAP and Bybit's BTCUSDT)."""
    return f"{product.split('-')[0]}/{SETTLE}:{SETTLE}"


def product_of(symbol: str) -> str | None:
    """'BTC/USDT:USDT' -> 'BTC-USD' when it is a USDT swap."""
    if not symbol or not symbol.endswith(f'/{SETTLE}:{SETTLE}'):
        return None
    return f"{symbol.split('/')[0]}-USD"


class FundingUnavailable(RuntimeError):
    """The funding history could not be read this cycle (not cached: the next cycle asks again)."""


def mid(book) -> float | None:
    if not book or not book.bids or not book.asks:
        return None
    return (book.bids[0][0] + book.asks[0][0]) / 2


def new_client_id() -> str:
    """Letters and digits, 31 characters: fits OKX (alphanumeric, at most 32) and Bybit (at most 36)."""
    return CLIENT_PREFIX + uuid.uuid4().hex[:28]


# ------------------------------------------------------------------ the demo perps client


class DemoPerps:
    """A demo perps venue's USDT perpetuals through ``lab.venues`` (the ccxt adapter). Refuses any venue not in
    ``VENUES``, any env but demo and any market type but perps."""

    def __init__(self, venue=None, vid: str | None = None):
        from lab.venues import LiveTradingRefused
        vid = getattr(venue, 'id', None) if venue is not None else (vid or venue_id())
        if vid not in VENUES:
            raise LiveTradingRefused(f"perps venue {vid!r} is not one of {', '.join(VENUES)} (PERPS_VENUE)")
        if venue is None:
            from lab import venues
            venue = venues.get(vid, env=ENV)
        if getattr(venue, 'env', None) != ENV or getattr(venue, 'kind', None) != 'perp':
            raise LiveTradingRefused(f"perps trade on {vid} env {ENV!r} perps only, not {getattr(venue, 'env', '?')} "
                                     f"{getattr(venue, 'kind', '?')}")
        self.v, self.id, self.spec = venue, vid, VENUES[vid]
        self.label = self.spec['venue']
        self._config: tuple[float, dict] | None = None
        self._funding: dict[str, tuple[float, float | None]] = {}
        self._mirror_last: dict[str, tuple[float, float]] = {}  # product -> (when, coins): last funding-read mirror target
        self._outside_alerted = False  # an outside position without a notional was reported (alert once per episode)
        self._price_alerted = False  # a listed holding without a usable price was reported (alert once per episode)
        self._reduce_only_logged: datetime | None = None  # last error event for a refused reduce-only order

    @property
    def configured(self) -> bool:
        return self.v.configured

    def on_test_host(self) -> bool:
        from lab.venues.ccxt_venue import on_test_host
        return on_test_host(self.id, self.v.ex)

    def config(self) -> dict:
        if not self._config or time.time() - self._config[0] > CONFIG_TTL:
            self._config = (time.time(), self.v.account_info())
        return self._config[1]

    def instruments(self) -> dict:
        """product -> Instrument for every active USDT-margined perpetual the demo lists ('BTC-USD' -> BTC/USDT:USDT)."""
        return {product_of(i.symbol): i for i in self.v.instruments('perp')
                if product_of(i.symbol) and i.active and i.settle == SETTLE and i.contract_size and i.expiry is None}

    def account(self) -> dict:
        """The USDT (margin currency) equity and the whole account's equity. OKX: /account/balance (its fetch_balance
        calls an endpoint demo trading refuses); others: ccxt's balance (Bybit unified: ``totalEquity``)."""
        num = lambda d, *keys: next((float(d[k]) for k in keys if (d or {}).get(k) not in (None, '')), None)
        if self.id == 'okx':
            from lab.venues.ccxt_venue import _okx_data
            b = _okx_data(self.v.ex.private_get_account_balance())[0]
            usdt = next((d for d in b.get('details') or [] if d.get('ccy') == SETTLE), {})
            return {'equity': num(usdt, 'eq', 'cashBal'), 'available': num(usdt, 'availEq', 'availBal'),
                    'total_equity': num(b, 'totalEq'), 'upl': num(usdt, 'upl'), 'margin_used': num(usdt, 'imr')}
        bal = self.v.ex.fetch_balance()
        pick = lambda k: (bal.get(k) or {}).get(SETTLE)
        info = ((((bal.get('info') or {}).get('result') or {}).get('list') or [{}])[0]) if isinstance(bal.get('info'), dict) else {}
        return {'equity': float(pick('total')) if pick('total') is not None else None,
                'available': float(pick('free')) if pick('free') is not None else None,
                'total_equity': num(info, 'totalEquity'), 'upl': None,
                'margin_used': float(pick('used')) if pick('used') is not None else None}

    def positions(self) -> list:
        return self.v.positions()

    def book(self, symbol: str):
        return self.v.book(symbol, 5)

    def funding_8h(self, symbol: str) -> float:
        """Average funding over the last 9 intervals, per 8 hours (cached for an hour). Positive: longs pay. A failed
        read, or an empty history (nothing to guard the mirror with), raises ``FundingUnavailable`` and is not cached,
        so the mirror does not trade the coin this cycle (fail closed) and asks again next cycle."""
        hit = self._funding.get(symbol)
        if hit and time.time() - hit[0] < FUNDING_TTL:
            return hit[1]
        try:
            rows = self.v.funding_history(symbol, limit=9)
        except Exception as e:
            raise FundingUnavailable(f'{symbol}: {type(e).__name__}: {str(e)[:120]}') from e
        if not rows:
            raise FundingUnavailable(f'{symbol}: no funding history')
        try:
            avg = sum(r.rate for r in rows) / len(rows)
            stamps = sorted(datetime.fromisoformat(r.ts.replace('Z', '+00:00')).timestamp() for r in rows if r.ts)
            hours = ((stamps[-1] - stamps[0]) / (len(stamps) - 1) / 3600) if len(stamps) > 1 else 8.0
            if hours > 0:
                avg *= 8.0 / hours
        except Exception as e:
            raise FundingUnavailable(f'{symbol}: {type(e).__name__}: {str(e)[:120]}') from e
        self._funding[symbol] = (time.time(), avg)
        return avg

    def resting_ours(self) -> list:
        """Our resting orders (client id prefix ``lab``). A full page raises ``PageFull`` carrying ours of those it listed."""
        from lab.venues import PageFull

        def ours(orders):
            return [o for o in orders if (o.client_id or '').startswith(CLIENT_PREFIX)]
        try:
            return ours(self.v.open_orders())
        except PageFull as e:
            raise PageFull(str(e), orders=ours(e.orders)) from None

    def cancel(self, order) -> None:
        self.v.cancel(order.id, order.symbol)

    def lookup(self, client_id: str, symbol: str):
        return self.v.order_by_client_id(client_id, symbol)

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        return self.v.set_leverage(symbol, leverage, 'cross')

    def place(self, symbol: str, side: str, contracts: float, price: float, client_id: str, reduce_only: bool = False):
        from lab.venues import OrderRequest
        return self.v.place(OrderRequest(symbol, side, client_id, qty=contracts, type='limit', limit_price=price,
                                         post_only=True, reduce_only=reduce_only, params=dict(self.spec['order_params'])))

    def fills(self, limit: int = 50) -> list:
        return self.v.fills(None, limit)

    def funding_payments(self, since: int | None) -> list[dict]:
        return self.v.funding_payments(since, FUNDING_PAGE)

    @property
    def funding_cover(self) -> int | None:
        """The last read's complete-from time (ms) for a venue read in windows (``CcxtVenue.funding_payments``), else None."""
        return getattr(self.v, 'funding_cover', None)


OkxPerps = DemoPerps  # the default venue's client (tests and callers that name OKX)


# ------------------------------------------------------------------ the plan (pure)


def mirror_coins(weights: dict, budget: float, mids: dict, instruments: dict, funding, held: dict,
                 where: str = 'OKX demo', funding_unknown: set | None = None) -> tuple[dict, dict]:
    """Coins per product for the mirror at ``budget``, and why any coin was left out. ``funding(product)`` is the
    average rate per 8 h (longs pay when positive); ``held`` (product -> contracts) switches the guard to its exit line.
    The guard fails closed: a coin whose funding cannot be read (``funding`` raises, or gives None: no history) is left
    out of the mirror this cycle and added to ``funding_unknown`` (when given), so ``cycle`` can keep a held coin's
    mirror part at its last target (``_keep_last_mirror``) instead of flattening it. The hedge of the Kalshi bets is
    not funding-guarded (a risk overlay, by design)."""
    coins, skipped = {}, {}
    for product, w in sorted(weights.items()):
        if not w:
            continue
        if product not in instruments:
            skipped[product] = f'not listed on {where}'
            continue
        try:
            rate, why = funding(product), 'no funding history'
        except Exception as e:
            rate, why = None, type(e).__name__
        if rate is None:
            skipped[product] = f'funding history unavailable this cycle ({why})'
            if funding_unknown is not None:
                funding_unknown.add(product)
            continue
        line = FUNDING_GUARD if held.get(product) else FUNDING_REENTER
        if rate * (1 if w > 0 else -1) > line:  # the side we would hold pays
            skipped[product] = f'funding {rate:.3%}/8h against the position'
            continue
        if not mids.get(product):
            skipped[product] = f'no {where} quote'
            continue
        coins[product] = budget * w / mids[product]
    return coins, skipped


def _lot_down(qty: float, step: float) -> float:
    """``qty`` (>= 0) rounded down to a multiple of ``step``, cleaned of float noise."""
    return round(math.floor(qty / step + 1e-9) * step, 8) if step else qty


def _toward_zero(qty: float, step: float) -> float:
    return math.copysign(_lot_down(abs(qty), step), qty) if qty else 0.0


def contract_step(inst, whole: bool | None = None) -> float:
    """The order-size step: 1 contract (whole contracts: OKX's default) or the instrument's own lot (``lotSz``/``minSz``,
    e.g. 0.01 BTC-USDT-SWAP contracts = 0.0001 BTC; Bybit BTCUSDT 0.001 BTC) (``whole_contracts``)."""
    whole = whole_contracts(inst.venue) if whole is None else whole
    lot = max(inst.lot_size or 0.0, inst.min_qty or 0.0) or 1.0
    return max(1.0, lot) if whole else lot


def gross_scale(targets: dict, held: dict, instruments: dict, mids: dict, budget: float, frozen: set,
                whole: bool | None = None, reserved_extra: float = 0.0) -> tuple[float, set]:
    """The pro-rata factor that keeps the gross target notional within ``EQUITY_CAP`` x ``budget``, and the products
    that get a target. Coins held in place (``frozen``) keep their notional and reserve it first. A coin whose scaled
    target rounds to less than one step would take budget without ever trading, so it is dropped (target 0) and the
    rest are rescaled; dropping only raises the factor, and a dropped coin stays at 0, so the cap holds.
    ``reserved_extra``: notional held on coins that cannot be priced from the book this cycle (see ``plan``)."""
    cap = EQUITY_CAP * budget
    reserved = reserved_extra + sum(abs(held.get(p, 0.0)) * instruments[p].contract_size * mids[p] for p in targets if p in frozen)
    live = {p for p, c in targets.items() if p not in frozen and c}
    scale = 1.0
    for _ in range(len(live) + 1):
        gross = sum(abs(targets[p]) * mids[p] for p in live)
        scale = min(1.0, max(0.0, cap - reserved) / gross) if gross > 0 else 1.0
        keep = {p for p in live if _toward_zero(scale * targets[p] / instruments[p].contract_size, contract_step(instruments[p], whole))}
        if keep == live:
            break
        live = keep
    return scale, live


def mirror_scale(mirror: dict, exposure: dict, live: set, mids: dict, left: float, s0: float, steps: int = 200) -> float:
    """The MIRROR part's scale when a reserve (``outside`` or unpriced notional) leaves ``left`` dollars of the cap for
    the coins that trade. The hedge part keeps ``s0``, the scale it has without the reserve: a reserve never cuts a
    Kalshi-bet hedge (deploy review a8f2eff item 2). The largest mirror scale in [0, s0] whose netted gross
    (sum of |mirror scale x mirror - s0 x exposure| x mid over ``live``) fits in ``left``; when none fits (the reserve
    plus the hedges alone exceed the cap), the one with the least gross, so the mirror never adds to it."""
    def gross(sm: float) -> float:
        return sum(abs(sm * mirror.get(p, 0.0) - s0 * exposure.get(p, 0.0)) * mids[p] for p in live)
    if gross(s0) <= left + 1e-9:
        return s0
    grid = [s0 * i / steps for i in range(steps, -1, -1)]
    i = next((k for k, sm in enumerate(grid) if gross(sm) <= left + 1e-9), None)
    if i is None:
        return min(grid, key=lambda sm: (round(gross(sm), 6), -sm))
    lo, hi = grid[i], grid[i - 1]  # gross is convex in the scale: fits at lo, not at hi; the edge lies between
    for _ in range(40):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if gross(m) <= left + 1e-9 else (lo, m)
    return lo


def outside_notional(positions: list, instruments: dict) -> tuple[float, list[str]]:
    """(notional, unknown symbols) of the positions this job cannot trade: a USDT swap whose instrument is not listed as
    active (delisted or suspended) or a position that is not a USDT swap at all. The notional is the venue's own (OKX
    ``notionalUsd``, ccxt ``notional``) and is reserved in the cap (``plan(outside=)``). A position without a usable
    notional (missing, not a number, or 0 on a non-zero position) is listed instead: ``cycle`` then sends only orders
    that reduce a position (``plan(no_increase=)``) rather than reserving the whole cap, which would flatten every
    mirror position and re-open them once the notional is reported again (the hedges are exempt from reserves)."""
    total, unknown = 0.0, []
    for p in positions:
        product = product_of(p.symbol)
        if (product and product in instruments) or not p.qty:
            continue
        try:
            value = abs(float(p.market_value))
        except (TypeError, ValueError):
            value = None
        if value is not None and math.isfinite(value) and value > 0:
            total += value
        else:
            unknown.append(p.symbol)
    return total, sorted(unknown)


def _held_price_fallbacks(held: dict, instruments: dict, books: dict, marks: dict) -> dict:
    """Listed nonzero holdings without a usable quote -> positive finite fallback price, or None if unvalued.

    Shared by the pure plan and the cycle's alert so both recognize the same valuation outage."""
    prices = {}
    for product, qty in held.items():
        if not qty or not instruments.get(product):
            continue
        m = mid(books.get(product))
        if m and math.isfinite(m) and m > 0:
            continue
        try:
            price = float(marks.get(product))
        except (TypeError, ValueError):
            price = 0.0
        prices[product] = price if math.isfinite(price) and price > 0 else None
    return prices


def plan(exposure: dict, mirror: dict, held: dict, instruments: dict, books: dict, budget: float,
         hold=frozenset(), blocked: dict | None = None, whole: bool | None = None, venue: str = DEFAULT_VENUE,
         marks: dict | None = None, outside: float = 0.0, no_increase: str | None = None,
         resting: dict | None = None) -> list[dict]:
    """One row per coin that needs an order (or cannot get one), netting the bets' hedge and the mirror.

    ``held``: product -> signed contracts; ``books``: product -> Book; ``hold``: products whose bet exposure is
    unknown this cycle (keep the position); ``blocked``: product -> reason no new order may be sent; ``marks``: product
    -> a price for held coins (the position's mark) so a held coin without a book this cycle still reserves its
    notional in the cap; without a positive finite price it reserves the whole cap and blocks position increases
    across the plan. ``outside``: notional held in positions this plan cannot trade (``outside_notional``), reserved
    in the cap against the mirror. ``resting``: product -> [(side, contracts or None, limit price or None)], our
    orders that may still rest on a held-back (``blocked``) coin; each such coin reserves, with its held position and
    against both parts, what they could add to the position if they fill (``_resting_reserve``); one that cannot be
    sized permits only reductions across the plan.

    A reserve (``outside`` or an unpriced held coin) lowers only the MIRROR part's scale (``mirror_scale``): held mirror
    positions get reduce-only orders down to what fits, as far as flat; the hedge part (``exposure``) keeps the scale it
    has without the reserve. Known reserves leave the Kalshi-bet hedges trading; unknown held exposure permits only
    reductions, including settle-window unwinds. After the rows, the cap is checked on the positions this cycle leaves
    (``_held_gross_cuts``).
    ``no_increase``: a reason; when set, only orders that shrink |position| are sent: an order that would cross zero is
    clipped to close the position (``|held|``, reduce-only), and an order that would open or grow a position is a hold
    with that reason. So nothing opens, grows or flips, while settle-window unwinds, sleeve cuts and kills still go out
    (a flip as far as flat).

    A row that only reduces the held position (opposite side, count <= |held|) carries ``reduce_only``."""
    blocked = blocked or {}
    marks = marks or {}
    tag, where = label(venue), display(label(venue))
    rows, targets, mids = [], {}, {}
    unpriced = max(0.0, outside or 0.0)
    fallback_prices = _held_price_fallbacks(held, instruments, books, marks)
    unknown_prices = sorted(p for p, price in fallback_prices.items() if price is None)
    for product in sorted(set(exposure) | set(mirror) | {p for p, q in held.items() if q}):
        inst = instruments.get(product)
        want = mirror.get(product, 0.0) - exposure.get(product, 0.0)
        if not inst:
            if want or held.get(product):
                rows.append({'venue': tag, 'product': product, 'ticker': product, 'status': f'not listed on {where}'})
            continue
        m = mid(books.get(product))
        if not m or not math.isfinite(m) or m <= 0:
            rows.append({'venue': tag, 'product': product, 'ticker': inst.venue_symbol, 'status': f'no {where} quote'})
            if held.get(product):  # still held: its notional counts against the cap
                price = fallback_prices[product]
                if price is not None:
                    unpriced += abs(held[product]) * inst.contract_size * price
                else:
                    unpriced += EQUITY_CAP * budget
            continue
        mids[product], targets[product] = m, want
    unsized, pending = [], 0.0  # pending: what a held-back coin's resting orders could add, reserved like its position
    for product, orders in sorted((resting or {}).items()):
        if product not in blocked:
            continue  # only a held-back coin keeps an order resting: every other coin's quotes were cancelled
        extra = _resting_reserve(product, orders, held, instruments, books)
        if extra is None:
            unsized.append(product)
        else:
            pending += extra
    if unknown_prices:
        reason = f"{', '.join(unknown_prices)} has no usable price: only reducing orders until valued"
        no_increase = '; '.join(why for why in (no_increase, reason) if why)
    if unsized:
        reason = f"{', '.join(unsized)} has a resting order of unknown size: only reducing orders until it is gone"
        no_increase = '; '.join(why for why in (no_increase, reason) if why)
    frozen = set(hold) | set(blocked)
    # The cap without the reserve sets both parts' scale; a reserve (outside or unpriced notional) then squeezes only the
    # mirror part (``mirror_scale``). Unknown-price holdings additionally forbid increases below; quoted reductions
    # and settle-window unwinds still go out.
    scale, live = gross_scale(targets, held, instruments, mids, budget, frozen, whole, reserved_extra=pending)
    hedge_scale = mirror_part = scale
    frozen_notional = pending + sum(abs(held.get(p, 0.0)) * instruments[p].contract_size * mids[p] for p in targets if p in frozen)
    if unpriced > 0:
        left = max(0.0, EQUITY_CAP * budget - frozen_notional - unpriced)
        mirror_part = mirror_scale(mirror, exposure, live, mids, left, scale)
    planned: dict = {}  # product -> (position after this cycle's order, target): the held-gross check below
    bases: dict = {}
    for product, coins in targets.items():
        inst, m = instruments[product], mids[product]
        size = inst.contract_size
        have = held.get(product, 0.0)
        base = {'venue': tag, 'product': product, 'coin': product.split('-')[0], 'symbol': inst.symbol,
                'ticker': inst.venue_symbol, 'name': f"{product.split('-')[0]} perpetual ({where})", 'held': have,
                'contract_size': size, 'exposure_coins': round(exposure.get(product, 0.0), 8),
                'mirror_coins': round(mirror.get(product, 0.0), 8)}
        if product in hold:
            rows.append({**base, 'side': 'hold', 'status': 'held: bet exposure unknown this cycle'})
            continue
        if product in blocked:
            rows.append({**base, 'side': 'hold', 'status': f'held: {blocked[product]}'})
            continue
        step = contract_step(inst, whole)
        scaled = mirror_part * mirror.get(product, 0.0) - hedge_scale * exposure.get(product, 0.0)  # = scale x coins, no reserve
        target = _toward_zero(scaled / size, step) if product in live else 0.0  # toward zero: never above the cap
        planned[product], bases[product] = (have, target), base
        gap = target - have
        flatten = target == 0 and have != 0
        if not flatten and (abs(gap) * size * m < MIN_NOTIONAL or abs(gap) < BAND * abs(target)):
            continue
        # A flatten closes everything, a fractional remainder included (the instrument's own lot); otherwise the
        # order is a multiple of the step (whole contracts are multiples of every OKX lot: 0.01, 0.1, 1).
        count = _lot_down(abs(have), contract_step(inst, False)) if flatten else _lot_down(abs(gap), step)
        if count <= 0:
            continue
        book = books[product]
        buy = gap > 0
        price = book.bids[0][0] if buy else book.asks[0][0]  # maker: join our side of the touch, never take
        reduces = have != 0 and (gap > 0) != (have > 0) and count <= abs(have) + 1e-12
        if no_increase and not reduces:  # only orders that shrink |position| go out (a settle unwind, a sleeve cut, a kill)
            crosses = have != 0 and (gap > 0) != (have > 0)
            if not crosses:
                rows.append({**base, 'side': 'hold', 'target': target, 'status': f'held: {no_increase}'})
                continue
            # A flip is clipped at zero: close the position (its fractional remainder included), never open the far side
            count, reduces = _lot_down(abs(have), contract_step(inst, False)), True
            if count <= 0:
                continue
        rows.append({**base, 'side': 'buy' if buy else 'sell', 'count': count, 'coins': round(count * size, 8),
                     'notional': round(count * size * m, 2), 'limit': price, 'mid': m, 'target': target,
                     'target_uncapped': round(coins / size, 4), 'maker': True, 'reduce_only': reduces, 'status': 'planned'})
        planned[product] = (have + (count if buy else -count), target)
    rows += _held_gross_cuts(rows, planned, bases, instruments, books, mids, budget, frozen_notional + unpriced, whole, targets)
    held_gross = frozen_notional + unpriced + sum(abs(held.get(p, 0.0)) * instruments[p].contract_size * mids[p]
                                                  for p in targets if p not in frozen)
    hedge = {p: -hedge_scale * exposure.get(p, 0.0) / instruments[p].contract_size for p in targets}
    _increase_cuts(rows, hedge, instruments, EQUITY_CAP * budget - held_gross, whole, frozen_notional + unpriced)
    return rows


def _increase_cuts(rows: list, hedge: dict, instruments: dict, free: float, whole: bool | None,
                   reserved: float = 0.0) -> None:
    """Fit this cycle's increases into ``free``, the cap left if none of this cycle's reductions fills (issue #3546).

    A planned row's growth is what it adds to |position| when it fills, max(0, |after| - |held|), at the mid. The part
    of it that brings |position| up to the Kalshi-bet hedge (``hedge``: product -> contracts, on the same side) is
    exempt, as from a reserve (``mirror_scale``): a late hedge leaves the bet unhedged. The hedge growth takes the free
    cap first; the rest of every growing row is scaled pro rata into what is left, its count lotted down. A row cut to
    nothing or below ``MIN_NOTIONAL`` becomes a hold; reductions are never touched. The hold names its cause: this
    cycle's reductions when one is pending, else ``reserved`` (held-in-place, outside and unpriced notional), which
    with the hedges leaves no room (issue #3593). Edits ``rows`` in place."""
    grow = []
    for i, r in enumerate(rows):
        if r.get('status') != 'planned' or r.get('reduce_only'):
            continue
        have = r['held']
        after = have + (r['count'] if r['side'] == 'buy' else -r['count'])
        growth = abs(after) - abs(have)
        if growth <= 1e-12:
            continue
        h = hedge.get(r['product'], 0.0)
        cover = abs(h) if h and (h > 0) == (after > 0) else 0.0
        exempt = min(growth, max(0.0, min(abs(after), cover) - abs(have)))
        grow.append((i, have, after, exempt, growth - exempt, r['contract_size'] * r['mid']))
    free -= sum(exempt * dollars for _, _, _, exempt, _, dollars in grow)
    want = sum(rest * dollars for _, _, _, _, rest, dollars in grow)
    if want <= max(0.0, free) + 1e-9:
        return
    f = max(0.0, free) / want
    reducing = any(r.get('status') == 'planned' and r['held'] and (r['side'] == 'buy') != (r['held'] > 0) for r in rows)
    why = ("waits for this cycle's reductions to fill" if reducing
           else f"${reserved:,.0f} reserved (held in place, outside this plan or unpriced) leaves no room after the hedges")
    for i, have, after, exempt, rest, _ in grow:
        r = rows[i]
        size, m = r['contract_size'], r['mid']
        new_abs = min(abs(after), abs(have) + exempt + f * rest)
        across = have != 0 and (after > 0) != (have > 0)  # a flip: close |held|, then open new_abs on the far side
        count = _lot_down(abs(have) + new_abs if across else new_abs - abs(have), contract_step(instruments[r['product']], whole))
        if across and count <= abs(have) + 1e-12:  # no room on the far side: the flip is clipped to close (reduce-only)
            count = _lot_down(abs(have), contract_step(instruments[r['product']], False))
            r.update(count=count, coins=round(count * size, 8), notional=round(count * size * m, 2), reduce_only=True,
                     capped='increase cut to the cap left if no reduction fills')
            continue
        if count <= 0 or count * size * m < MIN_NOTIONAL:
            kept = {k: v for k, v in r.items() if k not in ('count', 'coins', 'notional', 'limit', 'maker', 'reduce_only')}
            rows[i] = {**kept, 'side': 'hold', 'status': f'held: {why} (gross cap)'}
            continue
        r.update(count=count, coins=round(count * size, 8), notional=round(count * size * m, 2),
                 capped='increase cut to the cap left if no reduction fills')


def _resting_reserve(product: str, orders: list, held: dict, instruments: dict, books: dict) -> float | None:
    """The notional a held-back coin's resting orders of ours could add to its position if they fill, on top of the
    position itself (which the plan reserves already): worst case, every buy or every sell fills, priced at the higher
    of the mid and their limits. A resting reduction adds nothing. None when it cannot be sized: an order of unknown
    size or price, or a coin that is not listed."""
    inst = instruments.get(product)
    if not inst or not inst.contract_size or any(count is None for _, count, _ in orders):
        return None
    have = held.get(product, 0.0)
    buys = sum(count for side, count, _ in orders if side == 'buy')
    sells = sum(count for side, count, _ in orders if side != 'buy')
    worst = max(abs(have + buys), abs(have - sells)) - abs(have)
    if worst <= 1e-12:
        return 0.0
    m = mid(books.get(product))
    prices = [p for _, _, p in orders if p and math.isfinite(p) and p > 0] + ([m] if m and math.isfinite(m) and m > 0 else [])
    return worst * inst.contract_size * max(prices) if prices else None


def _resting_row(o) -> tuple:
    """(side, contracts still open or None, limit price or None) of one of our orders that may still rest."""
    left = None if o.qty is None else max(0.0, o.qty - (o.filled_qty or 0.0))
    return (o.side, left, o.limit_price)


def _held_gross_cuts(rows: list, planned: dict, bases: dict, instruments: dict, books: dict, mids: dict, budget: float,
                     reserved: float, whole: bool | None, targets: dict) -> list[dict]:
    """The cap binds on what is HELD after this cycle's orders, not only on the targets (deploy review a8f2eff item 3):
    the ``BAND`` lets a coin sit up to 30% above its target without trading, so held gross could reach ~1.3x the budget.
    When reserved + sum |position after this cycle| x mid is over ``EQUITY_CAP`` x ``budget``, coins held above their
    target that got no order get a reduce-only order down to the target, largest excess first, until it fits. Only
    toward the target: never below it, never across zero, so a hedge is never cut below what the plan wants."""
    cap = EQUITY_CAP * budget
    ordered = {r['product'] for r in rows if r.get('side') in ('buy', 'sell')}
    after = lambda: reserved + sum(abs(pos) * instruments[p].contract_size * mids[p] for p, (pos, _) in planned.items())
    excess = []
    for p, (have, target) in planned.items():
        if p in ordered or not have or (target and (target > 0) != (have > 0)) or abs(have) <= abs(target):
            continue
        count = _lot_down(abs(have) - abs(target), contract_step(instruments[p], whole))
        if count > 0:
            excess.append((count * instruments[p].contract_size * mids[p], p, count))
    out = []
    for _, p, count in sorted(excess, reverse=True):
        if after() <= cap + 1e-9:
            break
        inst, m, (have, target) = instruments[p], mids[p], planned[p]
        buy = have < 0
        book = books[p]
        out.append({**bases[p], 'side': 'buy' if buy else 'sell', 'count': count,
                    'coins': round(count * inst.contract_size, 8), 'notional': round(count * inst.contract_size * m, 2),
                    'limit': book.bids[0][0] if buy else book.asks[0][0], 'mid': m, 'target': target,
                    'target_uncapped': round(targets[p] / inst.contract_size, 4), 'maker': True, 'reduce_only': True,
                    'status': 'planned', 'why': 'held gross over the cap: reduced toward the target'})
        planned[p] = (have + (count if buy else -count), target)
    return out


# ------------------------------------------------------------------ logs (persistent volume)


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as f:
        f.write(json.dumps(row, default=str) + '\n')


def _read(path: Path, last: int = 5000) -> list[dict]:
    try:
        lines = path.read_text().splitlines()[-last:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def funding_read_enabled() -> bool:
    """``PERPS_FUNDING_READ=1`` turns the funding-payments read on (default off; ``0`` is the rollback)."""
    return os.environ.get('PERPS_FUNDING_READ', '0') == '1'


_FUNDING_READ_AT: dict[str, float] = {}  # venue id -> monotonic time of this process's last funding read


def funding_status(vid: str | None = None) -> dict | None:
    """The last funding read of venue ``vid`` (``record_funding``), or None when it was never read. Never raises."""
    try:
        doc = json.loads(funding_status_path(vid).read_text())
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _ms(stamp) -> int | None:
    try:
        return int(datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).timestamp() * 1000)
    except Exception:
        return None


def record_funding(okx: 'DemoPerps', now: datetime, force: bool = False) -> dict | None:
    """Append the funding payments venue ``okx`` reports since the newest one logged to ``<venue>_perps_funding.jsonl``
    (deduped by the venue's id) and write the read's status (``<venue>_perps_funding_status.json``: ``at``, ``ok``,
    ``error``, ``last_ok``, ``covered_from``: the earliest time from which every payment is logged, ``new``). None when
    the read is off or ran less than ``FUNDING_READ_EVERY`` ago. A failed read is a status with ``ok`` false and the
    error class, never zero funding. Read-only and after this cycle's orders: nothing here sizes, sends or stops."""
    if not funding_read_enabled():
        return None
    mono = time.monotonic()
    last = _FUNDING_READ_AT.get(okx.id)
    if not force and last is not None and mono - last < FUNDING_READ_EVERY:
        return None
    _FUNDING_READ_AT[okx.id] = mono
    at = now.isoformat(timespec='seconds')
    prior = funding_status(okx.id) or {}
    logged = _read(funding_log(okx.id), last=FUNDING_SCAN)
    seen = {r.get('id') for r in logged}
    newest = max((m for m in (_ms(r.get('ts')) for r in logged) if m is not None), default=None)
    since = newest if newest is not None else int(now.timestamp() * 1000) - FUNDING_LOOKBACK * 1000
    try:
        got = okx.funding_payments(since)
    except Exception as e:
        status = {**prior, 'at': at, 'ok': False, 'error': type(e).__name__, 'detail': str(e)[:120], 'new': 0}
    else:
        new = [r for r in got if r.get('id') not in seen]
        for r in new:
            _append(funding_log(okx.id), {**r, 'at': at, 'venue': okx.label})
        covered = prior.get('covered_from') if newest is not None else None
        cover = getattr(okx, 'funding_cover', None)  # a windowed read says where the venue answered whole (#2711)
        if isinstance(cover, int) and not isinstance(cover, bool):
            if cover > since or covered is None:  # a hole after ``since``: coverage restarts where the venue answered
                covered = datetime.fromtimestamp(max(cover, since) / 1000, timezone.utc).isoformat(timespec='seconds')
        elif len(got) >= FUNDING_PAGE:  # a full page may hide older payments: coverage starts at its oldest row
            covered = min((r['ts'] for r in got if r.get('ts')), default=covered)
        elif covered is None:
            covered = datetime.fromtimestamp(since / 1000, timezone.utc).isoformat(timespec='seconds')
        status = {'at': at, 'ok': True, 'error': None, 'detail': None, 'last_ok': at, 'covered_from': covered, 'new': len(new)}
    funding_status_path(okx.id).parent.mkdir(parents=True, exist_ok=True)
    funding_status_path(okx.id).write_text(json.dumps(status))
    return status


def order_owners(product: str, exposure_coins, mirror_coins, journal: dict | None) -> list[str]:
    """The ``alphas[]`` ids an order in ``product`` serves, by ``lab.desk.book.perp_owners`` (the split the Book page uses for
    the position): the Kalshi-bet hedge (``kalshi-hedge``) for the exposure part and each crypto sleeve in the journal
    that targets the coin (as ``kalshi_perps.mirror_weights`` sizes the mirror) for the mirror part. ``[]`` when
    unknown (a mirror part but no sleeve targets the coin)."""
    try:  # labels only: never in the way of an order
        from lab.desk import book
        sleeves = {name: {'unit': 'usd', 'targets': sl.get('notional') or {}}
                   for name, sl in ((journal or {}).get('sleeves') or {}).items() if isinstance(sl, dict) and sl.get('kind') == 'crypto'}
        value = {'exposure': {product: exposure_coins or 0.0}, 'mirror': {product: mirror_coins or 0.0}}
        return [a for a, _ in book.perp_owners(product.split('-')[0], value, sleeves) if a]
    except Exception:
        return []


ORDER_REASONS = ('hedge', 'mirror', 'hedge_mirror', 'unwind', 'kill', 'gross_cut')


def order_reason(row: dict, journal: dict | None) -> str | None:
    """Why one planned perps order goes out, for its orders-log row (#2233 T9; the Journal's close reason). Recorded
    only: read after the row is planned, never by the plan or the order. ``gross_cut``: the held-gross cut
    (``_held_gross_cuts``). A reducing order whose coin neither the bets' hedge nor the mirror wants: ``kill`` when a
    latched kill in the journal (``killed``) names a crypto sleeve whose fill book still holds the coin, else
    ``unwind`` (the bets settled or entered their settle window, or the sleeves' targets went to zero: ``plan`` nets
    one target per coin and cannot tell which). Otherwise which parts of the coin's target are non-zero (not which
    part moved): ``hedge`` (the bets' exposure), ``mirror`` (the crypto sleeves) or ``hedge_mirror`` (both). None when
    unreadable.
    Never raises."""
    try:
        if row.get('why'):
            return 'gross_cut'
        hedge, mirrored = bool(row.get('exposure_coins')), bool(row.get('mirror_coins'))
        if row.get('reduce_only') and not hedge and not mirrored:
            coin = str(row.get('coin') or str(row.get('product') or '').split('-')[0])
            killed = (journal or {}).get('killed') or {}
            fb = (journal or {}).get('fill_book')
            books = fb.get('sleeves') if isinstance(fb, dict) else None
            for name in (killed if isinstance(killed, dict) else {}):
                book = books.get(name) if isinstance(books, dict) else None
                qty = book.get('qty') if isinstance(book, dict) and book.get('kind') == 'crypto' else None
                if isinstance(qty, dict) and any(str(s).split('/')[0] == coin and q for s, q in qty.items()):
                    return 'kill'
            return 'unwind'
        return 'hedge_mirror' if hedge and mirrored else 'hedge' if hedge else 'mirror' if mirrored else None
    except Exception:
        return None


def fill_alpha(quote: dict) -> str | None:
    """The ``alphas[]`` id a perps fill belongs to, from its logged quote: its one owner (``owners``, see
    ``order_owners``), or None when the order served several (the fill row lists them in ``owners``) or none is known.
    A quote logged before ``owners`` was recorded: the hedge when it served only the hedge, else None (which sleeves it
    served was not logged)."""
    owners = quote.get('owners')
    if owners is None:
        from lab.desk.book import HEDGE_ALPHA
        return HEDGE_ALPHA if quote.get('exposure_coins') and not quote.get('mirror_coins') else None
    return owners[0] if len(owners) == 1 else None


def fill_coins(f, quote: dict, by_symbol: dict) -> float | None:
    """The coins a perps fill moved: its contracts × the instrument's contract value as the venue lists it now
    (``instruments()``: OKX ``ctVal``, Bybit 1), else the contract size logged with the order's quote. None when
    neither is known: never the contract count, which is 100× off on OKX BTC (0.01 BTC a contract)."""
    inst = by_symbol.get(f.symbol)
    size = (inst.contract_size if inst is not None else None) or quote.get('contract_size')
    try:
        size = float(size) if size else None
    except (TypeError, ValueError):
        size = None
    return round(f.qty * size, 8) if size and size > 0 and f.qty else None


def _observe_mainnet(vid: str, f, row: dict, quote: dict) -> None:
    """Hand one demo perps fill to the mainnet fill record (``lab.marketdata.fills.observe_fill``: same symbol on the
    venue's mainnet). Observe-only: the fill is queued for a background thread; this never raises, never waits on the
    network, and runs after this cycle's orders were sent. The record's size is the fill's coins (``fill_coins``), or
    null when the contract value is unknown: the price, and so the slippage, is still measured."""
    try:
        from lab.marketdata import fills
        from lab.venues import ccxt_venue
        coins = row.get('coins')
        maker, taker = ccxt_venue.EXCHANGES[vid]['fees']['perp']
        fee_model = abs(coins) * f.price * (taker if f.taker else maker) / 1e4 if coins and f.taker is not None else None
        fills.observe_fill(vid, ENV, f.symbol, f.side, f.price, abs(coins) if coins else None, f.ts, fill_id=f.id,
                           fee=f.fee if f.fee is not None and coins and f.fee_currency in (None, SETTLE) else None, fee_model=fee_model,
                           alpha=fill_alpha(quote), order_ts=quote.get('at'))
    except Exception:
        pass


def record_fills(okx: DemoPerps, mids: dict, now: datetime, log=None, instruments: dict | None = None) -> list[dict]:
    """Log every new fill of our orders with the venue's mid: at the quote (from ``orders_log``), when the fill was
    seen, and the venue's own mark price at the fill (OKX ``fillMarkPx``, Bybit ``markPrice``). Slippage is signed
    against us (bp vs the quote mid). ``coins`` is ``fill_coins`` (null when the contract value is unknown);
    ``instruments`` is this cycle's ``okx.instruments()``, read here when not given."""
    seen = {r.get('fill_id') for r in _read(fills_log(okx.id))}
    quotes = {r['client_id']: r for r in _read(orders_log(okx.id)) if r.get('client_id')}
    out = []
    by_symbol: dict | None = None
    for f in reversed(okx.fills(50)):  # oldest first
        if not (f.client_id or '').startswith(CLIENT_PREFIX) or not f.id or f.id in seen:
            continue
        if by_symbol is None:
            try:
                by_symbol = {i.symbol: i for i in (instruments if instruments is not None else okx.instruments()).values()}
            except Exception:
                by_symbol = {}  # no venue metadata: the quote's logged contract size, else no size
        product = product_of(f.symbol)
        q = quotes.get(f.client_id) or {}
        ref = q.get('mid') or mids.get(product)
        sign = 1 if f.side == 'buy' else -1
        info = (f.raw or {}).get('info') or {}
        mark = info.get('fillMarkPx') if info.get('fillMarkPx') not in (None, '') else info.get('markPrice')
        row = {'at': now.isoformat(timespec='seconds'), 'venue': okx.label, 'label': evidence_label(okx.id), 'fill_id': f.id,
               'order_id': f.order_id, 'client_id': f.client_id, 'symbol': f.symbol, 'ticker': info.get('instId') or info.get('symbol'),
               'product': product, 'side': f.side,
               'contracts': f.qty, 'coins': fill_coins(f, q, by_symbol),
               'price': f.price, 'fee': f.fee, 'fee_currency': f.fee_currency, 'maker': (not f.taker) if f.taker is not None else None,
               'ts': f.ts, 'mid_at_quote': q.get('mid'), 'mid_at_seen': mids.get(product),
               'mark_at_fill': float(mark) if mark not in (None, '') else None,
               'slippage_bps': round(sign * (f.price - ref) / ref * 1e4, 3) if ref else None,
               'alpha': fill_alpha(q) if q else None, 'owners': q.get('owners') if q else None,
               'reason': q.get('reason') if q else None}
        _append(fills_log(okx.id), row)
        seen.add(f.id)
        out.append(row)
        _observe_mainnet(okx.id, f, row, q)
        if log:
            head = f"Perps ({display(okx.label)}): filled {f.side} {f.qty:g} {row['ticker'] or f.symbol} at {f.price:g}"
            log('trade', f"{head} (mid {ref:g}, {row['slippage_bps']:+.1f} bp)" if ref else head,
                venue=okx.label, symbols=[row['ticker'] or f.symbol])
    return out


# ------------------------------------------------------------------ one cycle

_CLIENTS: dict[str, DemoPerps] = {}
_LEVERAGE_SET: dict[tuple[str, str], int] = {}  # (venue id, symbol) -> the leverage set in this process
# Reducing orders go out post-only AND reduce-only. OKX documents reduceOnly for SWAP orders in net mode and ccxt passes
# it through; that the demo accepts it together with post_only is not verified with a real order yet (read-only rule).
# If the venue refuses reduce-only (51205 "Reduce-Only is not available", or a rejection naming reduce-only), that order
# is withheld and logged as an error, never re-sent without the flag: no documented venue quirk needs the plain order,
# and one that fills after the position changed could open the far side. The error event repeats every REFUSED_RELOG
# while the refusal lasts, so ops/jobs/alerts.py's activity-errors class (3 events, or 50 minutes apart) pages on it.
REDUCE_ONLY_REFUSED = ('51205', 'reduce-only', 'reduce only')
REFUSED_RELOG = timedelta(minutes=30)
_UNKNOWN: dict[tuple[str, str], dict] = {}  # (venue id, client id) -> {symbol, product, at}: placement state unknown


def client(vid: str | None = None) -> DemoPerps:
    """One client per venue per process (its market metadata stays loaded; ccxt is imported here, lazily)."""
    vid = vid or venue_id()
    if vid not in _CLIENTS:
        _CLIENTS[vid] = DemoPerps(vid=vid)
    return _CLIENTS[vid]


def account_view(okx: DemoPerps, acct: dict, budget: float, instruments: dict, positions: list, mode: str) -> dict:
    """``accounts.perps`` in /api/desk: the demo perps account, labelled."""
    by_symbol = {i.symbol: i for i in instruments.values()}
    rows = []
    for p in positions:
        inst = by_symbol.get(p.symbol)
        size = inst.contract_size if inst else None
        coin = p.symbol.split('/')[0]
        raw = p.raw or {}
        num = lambda k: float(raw[k]) if raw.get(k) not in (None, '') else None
        rows.append({'venue': okx.label, 'symbol': p.symbol, 'ticker': raw.get('instId') or (inst.venue_symbol if inst else p.symbol),
                     'coin': coin, 'name': f'{coin} perpetual ({display(okx.label)})', 'side': 'LONG' if p.qty > 0 else 'SHORT',
                     'contracts': abs(p.qty), 'contract_size': size, 'coins': round(p.qty * size, 8) if size else None,
                     'entry_price': p.avg_price, 'mark': num('markPx'), 'notional': p.market_value, 'pnl': p.unrealized_pnl,
                     'margin': num('imr'), 'leverage': num('lever'), 'label': evidence_label(okx.id),
                     'purpose': 'hedge of the Kalshi crypto bets and/or the crypto trend sleeves (see the hedge view)'})
    return {'venue': okx.label, 'env': ENV, 'label': evidence_label(okx.id), 'mode': mode,
            'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'equity_budget': budget, 'budget_setting': budget_setting(), 'equity': acct.get('equity'), 'total_equity': acct.get('total_equity'),
            'available': acct.get('available'), 'margin_used': acct.get('margin_used'), 'leverage': leverage_setting(), 'positions': rows}


def kalshi_exposure(now: datetime) -> tuple[dict, set, str | None]:
    """The Kalshi demo crypto bets' coin exposure, the products whose exposure is unknown this cycle (hold their
    hedge) and a note. Without Kalshi demo credentials there is nothing to hedge."""
    from lab.scanners import engine as scanners
    from lab.predmarkets.kalshi_account import Kalshi
    demo = Kalshi('demo')
    if not demo.configured:
        return {}, set(), 'Kalshi demo not configured: no bets to hedge'
    try:
        held = demo.positions()
        positions = [p for p in held if p['ticker'].split('-')[0] in kalshi_perps.SERIES_PRODUCT]
        from lab.predmarkets import kalshi_trader
        con = scanners._db()
        try:  # the demo API answers some reads from a stale snapshot with no positions: never unwind hedges on one
            missing_bets = kalshi_trader.unconfirmed_bets(con, demo, held, now)
        finally:
            con.close()
    except Exception as e:
        return {}, set(BET_PRODUCTS), f'Kalshi demo read failed ({type(e).__name__}): bet hedges held'
    if not getattr(demo, 'positions_confirmed', True):  # the reads disagreed: one cycle
        return {}, set(BET_PRODUCTS), 'Kalshi demo positions reads disagreed (stale snapshot): bet hedges held'
    # A bet of the bot's that this read does not show holds only its own coin, and only for a hedged (crypto) series,
    # whose markets close at fixed hourly/daily times: a stale row on any other market never freezes BTC/ETH (the
    # hedge, the settle-window unwind or the sleeves' mirror, kills included; risk, PR #107).
    hold = {kalshi_perps.SERIES_PRODUCT[t.split('-')[0]] for t in missing_bets if t.split('-')[0] in kalshi_perps.SERIES_PRODUCT}
    note = f"Kalshi demo read shows no {', '.join(sorted(hold))} bet the bot holds (stale snapshot): those hedges held" if hold else None
    positions = [p for p in positions if kalshi_perps.SERIES_PRODUCT[p['ticker'].split('-')[0]] not in hold]
    if not positions:
        return {}, hold, note
    markets = {}
    for p in positions:
        hit = kalshi_perps._MARKETS.get(p['ticker'])
        if not hit or time.time() - hit[0] > 300:
            try:
                hit = (time.time(), scanners._get(f"{scanners.KALSHI}/markets/{p['ticker']}")['market'])
            except Exception:
                continue
            kalshi_perps._MARKETS[p['ticker']] = hit
        markets[p['ticker']] = hit[1]
    con = scanners._db()
    try:
        window = scanners.best_window(con)
    finally:
        con.close()
    spots = {}
    for prod in {kalshi_perps.SERIES_PRODUCT[p['ticker'].split('-')[0]] for p in positions}:
        try:
            spots[prod] = scanners._spot(prod)
        except Exception:
            continue
    sigmas = {prod: scanners._vol_per_minute(prod).get(window) for prod in spots}
    missing: set = set()
    exposure = kalshi_perps.target_hedges(positions, markets, spots, sigmas, scanners._prob, now, missing)
    return exposure, missing | hold, note


def cycle(execute: bool = False, now: datetime | None = None, okx: DemoPerps | None = None, exposure_fn=None,
          journal: dict | None = None, log=None, venue: str | None = None) -> dict:
    """One minute of perps: Kalshi bets' exposure + the crypto-trend mirror -> one post-only order per coin on the demo
    perps venue (``okx``, or ``venue`` / ``PERPS_VENUE``; OKX by default). Sends only with ``execute`` and the venue's
    kill switch on (``OKX_PERPS_TRADE=1``; ``BYBIT_PERPS_TRADE=1`` for Bybit), and not while ``KALSHI_PERPS_TRADE=1``;
    otherwise it plans (dry run) and reports what it would send. With ``execute`` on and the venue not trading it is
    cancel-only: our own resting quotes are withdrawn, nothing is placed. ``execute`` defaults to off (the scheduler
    passes ``LAB_LIVE_EXECUTE``)."""
    if safety.staging():  # STAGING=1: no perps order, cancel or leverage change, whatever OKX/BYBIT_PERPS_TRADE say
        return safety.skipped('perps.cycle', venue=okx.id if okx is not None else (venue or venue_id()), mode='staging', trades=[])
    now = now or datetime.now(timezone.utc)
    vid = okx.id if okx is not None else (venue or venue_id())
    spec = VENUES.get(vid, {'switch': f'{vid.upper()}_PERPS_TRADE', 'name': vid})
    kalshi_trading = os.environ.get('KALSHI_PERPS_TRADE', '0') == '1'
    trade = bool(execute) and trading_enabled(vid) and not kalshi_trading
    withdraw = bool(execute)  # cancel our own resting quotes: when trading, and cancel-only when the venue may not trade
    mode = 'trading' if trade else 'dry-run'
    switches = {spec['switch']: trading_enabled(vid), 'LAB_LIVE_EXECUTE': bool(execute), 'KALSHI_PERPS_TRADE': kalshi_trading}
    tag, where = label(vid), display(label(vid))
    base = {'venue': tag, 'env': ENV, 'mode': mode, 'switches': switches}
    from lab.venues import CREDENTIALS, LiveTradingRefused, OrderStateUnknown, PageFull
    try:
        okx = okx or client(vid)
    except LiveTradingRefused as e:
        return {**base, 'status': 'refused', 'reason': str(e), 'trades': []}
    if not okx.configured:
        names = '/'.join(CREDENTIALS.get(vid, ('', ()))[1]) or 'keys'
        return {**base, 'status': 'not_configured', 'reason': f'{names} not set', 'trades': [],
                'account': {'venue': tag, 'env': ENV, 'error': f'{where} keys not set', 'positions': []}}
    if not okx.on_test_host():
        return {**base, 'status': 'refused', 'trades': [],
                'reason': f'the {where} client is not on its demo host (OKX: the x-simulated-trading header is missing)'}
    cancelled: dict = {}  # order id -> (product, client id): cancels sent this cycle, confirmed before any order
    sent: dict = {}       # order id -> the order: what a cancel not yet confirmed may leave resting
    resting: dict = {}    # product -> [(side, contracts, limit)]: our orders that may still rest on a held-back coin

    def cancel_ours() -> dict:
        """Cancel our resting quotes (when ``withdraw``); products whose cancel failed get no new order this cycle."""
        failed = {}
        if not withdraw:
            return failed
        try:
            ours, full = okx.resting_ours(), None
        except PageFull as e:  # the list may be partial: cancel the orders of ours it does list, then place nothing
            ours, full = e.orders, e
        for o in ours:
            product = product_of(o.symbol) or o.symbol
            try:
                okx.cancel(o)
                cancelled[o.id], sent[o.id] = (product, o.client_id), o
            except Exception as e:
                failed[product] = f'stale order {o.client_id} not cancelled ({type(e).__name__})'
                resting.setdefault(product, []).append(_resting_row(o))
        if full is not None:
            raise PageFull(f'{full}; {len(cancelled)} of ours cancelled, {len(failed)} not, nothing placed',
                           orders=full.orders)
        return failed

    # Our resting quotes are withdrawn (and unknown orders resolved) first: before the checks and reads below that can
    # end the cycle (last minute's quotes were sized on numbers this cycle may not have), and BEFORE the positions are
    # read: a quote that fills between a position read and its cancel would otherwise be counted as unfilled and its
    # size sent again (double notional, or a flatten that flips the position). After the cancels nothing of ours rests
    # (``_unconfirmed_cancels`` checks), so the position read includes every fill of ours this cycle can know of.
    blocked = _resolve_unknown(okx, withdraw, cancelled, resting)
    failed = cancel_ours()
    blocked.update(failed)
    if withdraw and not trade:
        base['cancels'] = {'sent': len(cancelled), 'failed': failed}  # cancel-only: what the switch-off cycle withdrew

    cfg = okx.config()
    if not cfg.get('perps_enabled') or cfg.get('position_mode') != 'net_mode':
        return {**base, 'status': 'refused', 'trades': [],
                'reason': f"{where} account must allow perps in one-way (net) mode ({cfg.get('account_mode')}, {cfg.get('position_mode')})"}

    exposure, hold, note = (exposure_fn or kalshi_exposure)(now)
    instruments = okx.instruments()

    try:
        acct = okx.account()
    except Exception as e:
        acct = {'error': f'{type(e).__name__}: {str(e)[:120]}'}
    if not acct.get('equity'):
        # Without the balance the mirror reads as "hold nothing" and the cap is off: wait a minute rather than
        # trade on a missing number (our quotes were withdrawn above).
        return {**base, 'status': 'skipped', 'reason': acct.get('error') or f'{where} USDT equity unavailable', 'exposure': exposure,
                'trades': [], 'account': {'venue': tag, 'env': ENV, 'error': acct.get('error') or 'USDT equity unavailable', 'positions': []}}
    budget = min(acct['equity'], budget_setting())
    unconfirmed, still = _unconfirmed_cancels(okx, cancelled)
    for product, why in unconfirmed.items():
        blocked.setdefault(product, why)
    for o in still or ():
        resting.setdefault(product_of(o.symbol) or o.symbol, []).append(_resting_row(o))
    if still is None:  # the re-read failed: every order we sent a cancel for may still rest (an adopted one unsized)
        for oid, (product, _) in cancelled.items():
            resting.setdefault(product, []).append(_resting_row(sent[oid]) if oid in sent else (None, None, None))
    positions = okx.positions()
    held, foreign = {}, []
    for p in positions:
        product = product_of(p.symbol)
        if product:
            held[product] = held.get(product, 0.0) + p.qty
        else:
            foreign.append(p.symbol)  # not a USDT swap: not this job's, reported and left alone
    jr = (journal if journal is not None else _journal()) if mirror_enabled() else {}
    weights = kalshi_perps.mirror_weights(jr) if mirror_enabled() else {}
    wanted = (set(exposure) | {p for p, w in weights.items() if w} | {p for p, q in held.items() if q}) & set(instruments)
    books = {}
    for product in sorted(wanted):
        try:
            books[product] = okx.book(instruments[product].symbol)
        except Exception:
            continue
    mids = {p: mid(b) for p, b in books.items() if mid(b)}
    marks = {}
    for p in positions:
        product, raw = product_of(p.symbol), p.raw or {}
        price = next((float(raw[k]) for k in ('markPx', 'markPrice') if raw.get(k) not in (None, '')), None) or p.avg_price
        if product and price:
            marks[product] = float(price)
    unknown_funding: set = set()
    mirror, skipped = mirror_coins(weights, budget, mids, instruments, lambda p: okx.funding_8h(symbol_of(p)), held, where,
                                   funding_unknown=unknown_funding)
    mirror = _keep_last_mirror(okx, weights, mirror, skipped, unknown_funding, held, mids)
    outside, outside_unknown = outside_notional(positions, instruments)
    no_increase = None
    if outside_unknown:
        no_increase = f"{', '.join(outside_unknown)} reports no notional: only reducing orders until it does"
        if log and not okx._outside_alerted:
            try:  # once per episode; an alert never stands in the way of the cycle
                log('alert', f'Perps ({where}): {no_increase} (the cap cannot count it)', venue=tag, symbols=outside_unknown)
            except Exception:
                pass
        okx._outside_alerted = True
    else:
        okx._outside_alerted = False

    unknown_prices = sorted(p for p, price in _held_price_fallbacks(held, instruments, books, marks).items() if price is None)
    if unknown_prices:
        if log and not okx._price_alerted:
            try:  # once per episode; logging must never prevent a quoted reduction
                log('alert', f"Perps ({where}): {', '.join(unknown_prices)} has no usable price: "
                    'only reducing orders until valued', venue=tag, symbols=unknown_prices)
            except Exception:
                pass
        okx._price_alerted = True
    else:
        okx._price_alerted = False

    fence = _restore_fence()  # #467: a restored journal's weights open nothing; only reductions go out while it stands
    if fence:
        no_increase = '; '.join(why for why in (no_increase, FENCE_HOLD) if why)
    rows = plan(exposure, mirror, held, instruments, books, budget, hold=frozenset(hold), blocked=blocked, venue=vid, marks=marks,
                outside=outside, no_increase=no_increase, resting=resting)
    for row in rows:
        if row.get('status') != 'planned':
            continue
        if fence and not row.get('reduce_only'):  # belt and braces: the plan already holds every increase while fenced
            row.update(side='hold', status=f'held: {FENCE_HOLD}')
            continue
        if not trade:
            continue
        symbol = row['symbol']
        lev = leverage_setting()
        if _LEVERAGE_SET.get((vid, symbol)) != lev:
            try:
                okx.set_leverage(symbol, lev)
                _LEVERAGE_SET[(vid, symbol)] = lev
            except Exception as e:
                row['status'] = f'error: leverage not set ({type(e).__name__}: {str(e)[:100]})'
                continue
        cid = new_client_id()
        row['client_id'] = cid
        # The quote is recorded before it is sent: its mid is the slippage reference even if the reply is lost.
        _append(orders_log(vid), {'at': now.isoformat(timespec='seconds'), 'venue': tag, 'client_id': cid, 'symbol': symbol,
                             'ticker': row['ticker'], 'side': row['side'], 'contracts': row['count'], 'contract_size': row['contract_size'],
                             'limit': row['limit'], 'mid': row['mid'], 'bid': books[row['product']].bids[0][0],
                             'ask': books[row['product']].asks[0][0], 'exposure_coins': row['exposure_coins'],
                             'mirror_coins': row['mirror_coins'], 'post_only': True, 'leverage': lev,
                             'owners': order_owners(row['product'], row['exposure_coins'], row['mirror_coins'], jr),
                             'reason': order_reason(row, jr)})
        reduce_only = bool(row.get('reduce_only'))
        try:
            o = okx.place(symbol, row['side'], row['count'], row['limit'], cid, reduce_only=reduce_only)
            row.update(order_id=o.id, status=f'filled {o.filled_qty:g}/{row["count"]:g}' if o.filled_qty else 'quoted (maker, resting)')
            if reduce_only:
                okx._reduce_only_logged = None
        except OrderStateUnknown as e:
            _UNKNOWN[(vid, cid)] = {'symbol': symbol, 'product': row['product'], 'at': time.time(),
                                    'side': row['side'], 'count': row['count'], 'limit': row['limit']}
            row['status'] = f'state unknown: {str(e.cause)[:80]}; coin held until found by client id'
        except Exception as e:
            row['status'] = f'error: {type(e).__name__}: {str(e)[:120]}'
            if reduce_only and any(k in str(e).lower() for k in REDUCE_ONLY_REFUSED):
                row['status'] = (f'error: reduce-only refused by {where} ({type(e).__name__}: {str(e)[:80]}); '
                                 'order withheld, never sent without reduce-only')
                last = okx._reduce_only_logged
                if log and (last is None or now - last >= REFUSED_RELOG):
                    try:  # every REFUSED_RELOG while it lasts (activity-errors pages on it); never in the cycle's way
                        log('error', f"Perps ({where}): reduce-only refused on {row['ticker']}: reducing orders are "
                            'withheld until the venue accepts reduce-only', venue=tag, symbols=[row['ticker']])
                    except Exception:
                        pass
                    okx._reduce_only_logged = now
    try:
        fills = record_fills(okx, mids, now, log, instruments)
    except Exception as e:
        fills = [{'error': f'{type(e).__name__}: {str(e)[:120]}'}]
    try:  # after the orders, read-only; a failure is the status's own row, never in the way of the cycle
        funding = record_funding(okx, now)
    except Exception as e:
        funding = {'ok': False, 'error': type(e).__name__}
    try:
        view = account_view(okx, acct, budget, instruments, okx.positions() if trade else positions, mode)
    except Exception as e:
        view = {'venue': tag, 'env': ENV, 'error': f'{type(e).__name__}', 'positions': []}
    out = {**base, 'status': 'ok', 'exposure': exposure, 'mirror': mirror, 'mirror_skipped': skipped, 'spots': mids,
           'equity_budget': budget, 'trades': rows, 'fills': fills, 'account': view}
    if hold:
        out['held_back'] = sorted(hold)
    if note:
        out['note'] = note
    if foreign:
        out['foreign_positions'] = sorted(foreign)
    if funding:
        out['funding'] = funding
    if outside:
        out['outside_notional'] = round(outside, 2)  # reserved in the cap: positions this job cannot trade
    if outside_unknown:
        out['outside_unknown'] = outside_unknown     # no notional: only reducing orders this cycle
    if fence:
        out['restore_fence'] = {'reason': fence.get('reason'), 'error': fence.get('error'), 'rule': FENCE_RULE,
                                'withheld': sorted(r['product'] for r in rows
                                                   if r.get('side') == 'hold' and FENCE_HOLD in str(r.get('status')))}
    return out


def _keep_last_mirror(okx: DemoPerps, weights: dict, mirror: dict, skipped: dict, unknown: set, held: dict, mids: dict) -> dict:
    """The mirror with a held coin whose funding cannot be read kept at its last target (risk review of #83).

    Each coin's mirror target computed with its funding read (and a quote) is remembered on the client (per venue, per
    process). When the read then fails for a coin we hold, its mirror part stays at that target for up to
    ``FUNDING_TTL`` (no flatten and re-buy); only the mirror part is kept: ``plan`` still nets this cycle's bet
    exposure, so the Kalshi-bet hedge keeps trading, the settle-window unwind included. Older than ``FUNDING_TTL``, or
    never computed in this process, the mirror part is dropped (the hedge alone remains), as before the funding hold.
    A coin we do not hold is not opened. A killed sleeve's weight is 0, so its coin is never kept; other weight changes
    are not followed while the read fails (at most ``FUNDING_TTL``)."""
    now, last, mirror = time.time(), okx._mirror_last, dict(mirror)
    for product, w in weights.items():
        if w and product not in unknown and product in mids:
            last[product] = (now, mirror.get(product, 0.0))
    for product in sorted(unknown):
        hit = last.get(product)
        if not held.get(product):
            continue
        if hit and now - hit[0] < FUNDING_TTL:
            if hit[1]:
                mirror[product] = hit[1]
            skipped[product] += f'; mirror kept at its last target ({hit[1]:.8g} coins, {int((now - hit[0]) // 60)} min old)'
        else:
            skipped[product] += '; last mirror target older than the funding cache (or none): mirror part dropped'
    return mirror


def _unconfirmed_cancels(okx: DemoPerps, cancelled: dict) -> tuple[dict, list | None]:
    """(products whose cancel this cycle is not confirmed, our cancelled orders still listed). OKX acknowledges a
    cancel asynchronously, so an order it accepted a cancel for can still rest (and fill) for a moment. Our open orders
    are read once more after the cancels; a cancelled order still listed blocks its coin this cycle (the next cycle
    cancels again or finds it gone) and is returned so the plan reserves it. When that read fails, every coin with a
    cancel this cycle is blocked and the list is None (fail closed). ``cancelled``: order id -> (product, cid)."""
    if not cancelled:
        return {}, []
    try:
        listed = [o for o in okx.resting_ours() if o.id in cancelled]
    except Exception as e:
        return {product: f'cancel of {cid} not confirmed (open orders unreadable: {type(e).__name__})'
                for product, cid in cancelled.values()}, None
    return {cancelled[o.id][0]: f'cancel of {cancelled[o.id][1]} not confirmed yet (asynchronous ack)' for o in listed}, listed


def _resolve_unknown(okx: DemoPerps, trade: bool, cancelled: dict | None = None, resting: dict | None = None) -> dict:
    """Products blocked by an order whose placement state is unknown on this client's venue. Found orders are adopted
    (cancelled if still resting, when ``trade``, which ``cycle`` sets while trading and cancel-only, and noted in
    ``cancelled`` for ``_unconfirmed_cancels``); unresolved ones block their coin until ``UNKNOWN_TTL``. ``resting``
    (product -> [(side, contracts, limit)]) gets what may still rest on a blocked coin: the order as placed for an
    unresolved one (contracts None when not recorded), a found order whose cancel failed.

    With ``LAB_LIVE_EXECUTE`` off (a dry run) a found order is forgotten without being cancelled: a dry run sends
    nothing. The next cycle with it on (trading or cancel-only) withdraws any quote of ours that is still resting."""
    resting = {} if resting is None else resting
    as_placed = lambda u: resting.setdefault(u['product'], []).append((u.get('side'), u.get('count'), u.get('limit')))
    blocked = {}
    for key, u in list(_UNKNOWN.items()):
        vid, cid = key
        if vid != okx.id:
            continue  # another venue's order: resolved by that venue's client
        try:
            o = okx.lookup(cid, u['symbol'])
        except Exception:
            o = None
            if time.time() - u['at'] < UNKNOWN_TTL:
                blocked[u['product']] = f'order {cid} state unknown (lookup failed)'
                as_placed(u)
                continue
        if o is not None:
            if trade and o.status in ('open', 'partially_filled'):
                try:
                    okx.cancel(o)
                except Exception:
                    blocked[u['product']] = f'order {cid} found resting, cancel failed'
                    resting.setdefault(u['product'], []).append(_resting_row(o))
                    continue
                if cancelled is not None and o.id:
                    cancelled[o.id] = (u['product'], cid)
            del _UNKNOWN[key]
        elif time.time() - u['at'] >= UNKNOWN_TTL:
            del _UNKNOWN[key]  # never reached OKX (or long gone): positions already reflect any fill
        else:
            blocked[u['product']] = f'order {cid} state unknown'
            as_placed(u)
    return blocked


def _restore_fence() -> dict | None:
    """The post-restore entry fence the Alpaca trader reads (``lab.trading.live.restore_fence`` on ``live.STATE_DIR``, where the
    mirror's journal is read too), or None. Fails closed: a read that raises counts as a fence with ``error`` set."""
    try:
        from lab.trading import live
        return live.restore_fence()
    except Exception as e:
        why = f'cannot be checked ({type(e).__name__})'
        return {'fenced': True, 'error': why, 'reason': f'restore fence marker {why}', 'status': None}


def _journal() -> dict:
    from lab.trading import live
    return live._journal()


def main(argv=None) -> int:
    """Dry run: plan one cycle against the real demo account (OKX by default) and print it. Never sends, cancels or
    sets leverage."""
    import argparse
    ap = argparse.ArgumentParser(prog='python -m lab.trading.perps', description=main.__doc__)
    ap.add_argument('--json', action='store_true', help='print the whole cycle result as JSON')
    ap.add_argument('--journal', help="a journal JSON file for the mirror's sleeve weights (default: this machine's lab.trading.live journal)")
    ap.add_argument('--venue', choices=sorted(VENUES), help='the perps venue to plan on (default: PERPS_VENUE, else okx)')
    a = ap.parse_args(argv)
    journal = None
    if a.journal:
        with open(a.journal) as f:
            journal = json.load(f)
    result = cycle(execute=False, journal=journal, venue=a.venue)
    if a.json:
        print(json.dumps(result, indent=1, default=str))
        return 0 if result.get('status') == 'ok' else 1
    acc = result.get('account') or {}
    print(f"venue {result['venue']} env {result['env']} mode {result['mode']} status {result['status']}"
          + (f" ({result.get('reason')})" if result.get('reason') else ''))
    print(f"switches {result.get('switches')}; whole contracts {whole_contracts(a.venue or venue_id())}")
    if acc.get('equity') is not None:
        print(f"equity USDT {acc['equity']:,.2f} (account total {acc.get('total_equity') or 0:,.2f}); "
              f"budget {acc['equity_budget']:,.2f} (PERPS_BUDGET_USD {acc['budget_setting']:,.0f}); leverage {acc['leverage']}x")
        print(f"positions {[(p['ticker'], p['side'], p['contracts']) for p in acc.get('positions') or []]}")
    for k in ('exposure', 'mirror', 'mirror_skipped', 'held_back', 'note', 'foreign_positions', 'outside_notional', 'restore_fence'):
        if result.get(k):
            print(f"{k} {result[k]}")
    trades = result.get('trades') or []
    print(f"planned orders: {sum(1 for t in trades if t.get('status') == 'planned')}")
    for t in trades:
        print('  ' + ', '.join(f'{k}={t[k]}' for k in ('ticker', 'side', 'count', 'coins', 'notional', 'limit', 'mid', 'target',
                                                           'held', 'exposure_coins', 'mirror_coins', 'status') if k in t))
    return 0 if result.get('status') == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())

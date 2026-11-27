"""Kalshi perpetual futures ("perps") on the demo account: RETIRED as a trading venue on 2026-09-25.

User decision (2026-09-25): the hedge and the crypto-trend mirror moved to OKX demo (``lab.trading.perps``). Kalshi demo
perps are synthetic microstructure (bots trading 1-contract lots across a ~0.57% spread, trade-to-trade noise ~40x
Coinbase, funding ~84x production): their P&L is labelled "demo, not evidence" (``EVIDENCE_LABEL``) and nothing is
sized or judged on them. What remains here:
* ``unwind_cycle``: a one-time flatten of any KX*PERP position left on the demo account, through the same
  ``rebalance`` path and maker rules as before (post-only at the touch, target 0), after which the venue is no
  longer read (``retired``);
* ``account_view`` for the terminal until flat, and the helpers ``lab.trading.perps`` reuses (``target_hedges``,
  ``mirror_weights``, the bands and guards);
* ``hedge_cycle``, the old Kalshi hedge, runs only with ``KALSHI_PERPS_TRADE=1`` (a rollback switch, default off;
  OKX then only plans, so the bets are never hedged twice).

The notes below describe how the hedge worked on Kalshi (the OKX version keeps the same economics).

The two Kalshi books work together: the bot's BTC/ETH price bets (event contracts) carry
directional exposure to the coin, and a perp position offsets it, so what remains is the
bet on whether Kalshi mispriced the probability. Hedging adds no edge; it removes most of the
price noise from the crypto scanner's results, so a real edge (or its absence) shows up in far
fewer settled events.

* Exposure: each open Kalshi crypto position's sensitivity to the coin price, from the same
  model the scanner prices with (``scanners._prob``, finite difference), in coins.
* Hedge: short (or long) perps to bring the net coin exposure to zero, rebalanced every
  minute when the gap is worth more than ``MIN_NOTIONAL``; within ``STOP_MINUTES`` of a
  contract's settlement its exposure is excluded (it swings too fast to follow and is about to
  settle anyway), so the hedge unwinds as contracts expire.
* Economics first: near expiry a $50 hourly binary can carry $1,000+ of coin exposure that swings
  every minute, and re-hedging it with taker orders (12 bp) would cost more than the bets earn. So
  the hedge only trades when the gap exceeds ``BAND`` (30%) of the target and ``MIN_NOTIONAL``, stops
  ``STOP_MINUTES`` (15) before a contract settles, is capped at the perps account's equity, and uses
  post-only maker orders (2 bp) at the touch, cancelled and re-placed each cycle if unfilled.

Costs (fee tier 0, verified 2026-09-25): 12 bp taker, 2 bp maker; funding every 8 h (capped
at 2% per interval). Caution: demo BTC perp funding has run near 0.65% per 8 h while production
averages about 0.007%, so demo funding P&L is not representative.
"""
from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timezone

from lab.trading import safety
from lab.predmarkets.kalshi_account import Kalshi

DEMO_HOST = 'https://external-api.demo.kalshi.co'
PERP = {'BTC-USD': 'KXBTCPERP1', 'ETH-USD': 'KXETHPERP1'}
SERIES_PRODUCT = {'KXBTCD': 'BTC-USD', 'KXBTC': 'BTC-USD', 'KXETHD': 'ETH-USD', 'KXETH': 'ETH-USD'}
MIN_NOTIONAL = 100.0  # dollars of coin exposure before a hedge trade is worth its fee
STOP_MINUTES = 15
BAND = 0.30           # re-hedge only when the gap exceeds 30% of the target
EQUITY_CAP = 1.0      # each coin's perp position is at most this multiple of the perps account's equity
SLIP = 0.001
NAMES = {'KXBTCPERP1': 'Bitcoin perpetual', 'KXETHPERP1': 'Ether perpetual'}
VENUE = 'kalshi_demo_perps'
EVIDENCE_LABEL = 'demo, not evidence'


def trading_enabled() -> bool:
    """``KALSHI_PERPS_TRADE=1`` restores the old Kalshi hedge (rollback); default off: the venue is only unwound."""
    return os.environ.get('KALSHI_PERPS_TRADE', '0') == '1'


def unwind_enabled() -> bool:
    """``KALSHI_PERPS_UNWIND=0`` stops the flatten of the retired venue (default on). It is its own switch: ``KALSHI_HEDGE=0``
    stops the hedge and mirror job, but a leftover position must still be closed (it only reduces, to zero)."""
    return os.environ.get('KALSHI_PERPS_UNWIND', '1') == '1'


def limits() -> dict:
    """The hedge's limits for the terminal (``hedge.limits`` in /api/desk and /api/pulse)."""
    return {'band': BAND, 'min_notional': MIN_NOTIONAL, 'stop_before_settle_min': STOP_MINUTES, 'equity_cap': EQUITY_CAP}


class Perps:
    """Signed client for the demo perps exchange (same credentials as the demo account)."""

    def __init__(self):
        self.k = Kalshi('demo', base=DEMO_HOST)

    @property
    def configured(self) -> bool:
        return self.k.configured

    def enabled(self) -> bool:
        return bool(self.k.get('/margin/enabled').get('enabled'))

    def market(self, ticker: str) -> dict:
        body = self.k.get(f'/margin/markets/{ticker}')
        return body.get('market', body)

    def book(self, ticker: str) -> dict:
        return self.k.get(f'/margin/markets/{ticker}/orderbook').get('orderbook', {})

    def balance(self) -> dict:
        # available_balance is only computed on request (it reads 0 otherwise; costs 50 rate-limit tokens)
        return self.k.get('/margin/balance?compute_available_balance=true')

    def positions(self) -> dict[str, float]:
        out = {}
        for p in self.k.get('/margin/positions').get('positions', []):
            if float(p.get('position') or 0) and int(p.get('subaccount') or 0) == 0:
                out[p['market_ticker']] = out.get(p['market_ticker'], 0.0) + float(p['position'])
        return out

    def raw_positions(self) -> list[dict]:
        return [p for p in self.k.get('/margin/positions').get('positions', []) if float(p.get('position') or 0)]

    def order(self, ticker: str, side: str, price: float, count: float, reduce_only: bool = False, maker: bool = True,
              client_order_id: str | None = None) -> dict:
        """Maker by default: post-only good-till-cancelled at the given price (the touch). Retried on 5xx like
        event orders; before a re-send the quote is looked for among resting orders by its client order id.
        ``client_order_id`` is for the venue adapter (``lab.venues.kalshi``); the hedge lets it default."""
        cid = client_order_id or f'lab-hedge-{uuid.uuid4().hex[:16]}'
        return self.k._call('POST', '/margin/orders', {
            'ticker': ticker, 'client_order_id': cid, 'side': side, 'count': f'{count:.2f}',
            'price': f'{price:.4f}', 'time_in_force': 'good_till_canceled' if maker else 'immediate_or_cancel',
            'self_trade_prevention_type': 'maker', 'post_only': maker, 'reduce_only': reduce_only, 'subaccount': 0},
            lookup=lambda: self.find_order(cid))

    def find_order(self, client_order_id: str) -> dict | None:
        """A hedge quote that reached the exchange although its response was lost (one request, no retries)."""
        orders = self.k._send('GET', '/margin/orders?status=resting', timeout=5).get('orders', [])
        o = next((o for o in orders if o.get('client_order_id') == client_order_id), None)
        return {**o, 'recovered': True} if o and o.get('order_id') else None

    def resting_hedges(self) -> list[dict]:
        orders = self.k.get('/margin/orders?status=resting').get('orders', [])
        return [o for o in orders if (o.get('client_order_id') or '').startswith('lab-hedge-')]

    def cancel(self, order_id: str) -> dict:
        return self.k._call('DELETE', f'/margin/orders/{order_id}')


def position_delta(market: dict, side: str, contracts: float, spot: float, sigma_min: float, minutes: float, prob) -> float:
    """Coins of exposure of a Kalshi crypto position (YES pays $1 when the event happens)."""
    h = spot * 1e-4
    up, down = prob(market, spot + h, sigma_min, minutes), prob(market, spot - h, sigma_min, minutes)
    if up is None or down is None:
        return 0.0
    d = (up - down) / (2 * h)  # dollars of YES value per dollar of spot, per contract
    return contracts * d * (1 if side == 'yes' else -1)


def target_hedges(kalshi_positions: list[dict], markets: dict, spots: dict, sigmas: dict, prob, now: datetime,
                  missing: set | None = None) -> dict:
    """Net coin exposure per product and the perp contracts that would offset it. A product whose exposure
    cannot be computed this cycle (market, spot or volatility unavailable, or a strike the model cannot
    price) is added to ``missing``: its hedge must be held, not unwound as if the bets had no exposure. A product whose
    bets are all inside ``STOP_MINUTES`` of settlement is known and deliberately unhedged: it reads 0.0, not absent
    (absent reads as "exposure unknown" in the hedge view)."""
    exposure: dict[str, float] = {}
    missing = set() if missing is None else missing
    for p in kalshi_positions:
        product = SERIES_PRODUCT.get(p['ticker'].split('-')[0])
        if not product:
            continue
        m = markets.get(p['ticker'])
        if not m or product not in spots or not sigmas.get(product):
            missing.add(product)
            continue
        minutes = (datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')) - now).total_seconds() / 60
        if minutes <= STOP_MINUTES:
            exposure.setdefault(product, 0.0)
            continue
        if prob(m, spots[product], sigmas[product], minutes) is None:
            missing.add(product)
            continue
        q = float(p.get('position_fp') or p.get('position') or 0)
        side, n = ('yes' if q > 0 else 'no'), abs(q)
        exposure[product] = exposure.get(product, 0.0) + position_delta(m, side, n, spots[product], sigmas[product], minutes, prob)
    return exposure


def rebalance(perps: Perps, exposure: dict[str, float], spots: dict[str, float], contract_size: dict[str, float],
              execute: bool = True, equity: float | None = None, mirror: dict[str, float] | None = None,
              tickers: dict[str, str] | None = None, hold: set | frozenset = frozenset()) -> list[dict]:
    """Move perps toward -exposure when the gap is worth it (band + minimum), capped at the
    perps account's equity, with post-only orders at the touch; stale hedge orders are cancelled first."""
    if execute:
        for o in perps.resting_hedges():  # last cycle's unfilled quotes are stale now
            try:
                perps.cancel(o['order_id'])
            except Exception:
                pass
    held = perps.positions()
    out = []
    mirror = mirror or {}
    for product, ticker in (tickers or PERP).items():
        size = contract_size.get(ticker)
        if not size or product not in spots:
            continue
        if product in hold:  # the bets' exposure is unknown this cycle: keep the position as it is
            out.append({'ticker': ticker, 'name': NAMES.get(ticker, ticker), 'side': 'hold', 'status': 'held: bet exposure unknown this cycle',
                        'held': held.get(ticker, 0.0)})
            continue
        # contracts (long > 0, short < 0): the strategy's own coins minus the Kalshi bets' coin exposure
        target = (mirror.get(product, 0.0) - exposure.get(product, 0.0)) / size
        if equity:
            cap = EQUITY_CAP * equity / (size * spots[product])  # at most 1x the perps account's equity per coin
            target = max(-cap, min(cap, target))
        have = held.get(ticker, 0.0)
        gap = target - have
        unwinding = abs(target) < 1 and abs(have) >= 1
        if not unwinding and (abs(gap) * size * spots[product] < MIN_NOTIONAL or abs(gap) < BAND * abs(target)):
            continue
        count = float(int(abs(gap)))  # the exchange rejects fractional contract counts ("invalid_order_size")
        if count < 1:
            continue
        book = perps.book(ticker)
        # maker: a buy joins the best bid, a sell joins the best ask (post-only never takes)
        levels = book.get('bids' if gap > 0 else 'asks') or []
        if not levels:
            out.append({'ticker': ticker, 'status': 'no demo liquidity', 'gap': gap})
            continue
        price = max(float(p) for p, _ in levels) if gap > 0 else min(float(p) for p, _ in levels)
        row = {'ticker': ticker, 'name': NAMES.get(ticker, ticker), 'side': 'buy' if gap > 0 else 'sell', 'count': count,
               'limit': round(price, 4), 'target': round(target, 2), 'held': have, 'maker': True,
               'exposure_coins': round(exposure.get(product, 0.0), 6), 'mirror_coins': round(mirror.get(product, 0.0), 6),
               'status': 'planned'}
        if execute:
            try:
                # No reduce_only: the exchange rejects it on post-only quotes, and the count never exceeds
                # the gap, so a reducing order cannot flip the position anyway.
                o = perps.order(ticker, 'bid' if gap > 0 else 'ask', round(price, 4), count)
                filled = float(o.get('fill_count') or o.get('fill_count_fp') or 0)
                row.update(status=f'filled {filled:g}/{count:g}' if filled else 'quoted (maker, resting)', order_id=o.get('order_id'))
            except Exception as e:
                row.update(status=f'error: {str(e)[:120]}')
        out.append(row)
    return out


def account_view(perps: Perps) -> dict:
    """The perps side of the demo account for the terminal."""
    bal = perps.balance()
    sub0 = next((b for b in bal.get('subaccount_balances', []) if int(b.get('subaccount') or 0) == 0), {})
    positions = []
    for p in perps.raw_positions():
        q = float(p['position'])
        positions.append({'ticker': p['market_ticker'], 'name': NAMES.get(p['market_ticker'], p['market_ticker']),
                          'side': 'LONG' if q > 0 else 'SHORT', 'contracts': abs(q), 'entry_price': float(p.get('entry_price') or 0),
                          'pnl': float(p.get('unrealized_pnl') or 0), 'fees': float(p.get('fees') or 0),
                          'margin': float(p.get('margin_used') or 0), 'label': EVIDENCE_LABEL,
                          'purpose': ('hedge of Kalshi crypto bets and/or the crypto trend sleeves (see the hedge view)' if trading_enabled()
                                      else 'left over from the retired Kalshi demo perps: being flattened (perps now trade on OKX demo)')})
    return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'venue': VENUE, 'label': EVIDENCE_LABEL,
            'status': 'trading' if trading_enabled() else 'unwinding' if positions else 'flat',
            'equity': float(sub0.get('account_equity') or 0),
            'available': float(sub0.get('available_balance') or 0), 'settled_funds': float(bal.get('settled_funds') or 0),
            'margin_used': float(sub0.get('initial_margin') or 0), 'positions': positions}


_RETIRED = False
_FLAT_READS = 0
RETIRE_AFTER = 3  # consecutive flat reads (one a minute) before the venue is no longer read: one empty snapshot is not flat


def retired() -> bool:
    """True once this process saw the Kalshi demo perps flat with none of our quotes resting ``RETIRE_AFTER`` cycles
    in a row (and trading is off): the venue is then no longer read or traded."""
    return _RETIRED and not trading_enabled()


def unwind_cycle(execute: bool = True, perps: 'Perps | None' = None) -> dict:
    """The one-time flatten of the retired Kalshi demo perps: every KX*PERP position of subaccount 0 is taken to zero
    through ``rebalance`` (target 0: post-only at the touch, whole contracts, stale quotes cancelled first), minute by
    minute, until nothing is held or resting. A remainder under one contract cannot be traded (whole contracts only)
    and counts as flat. Runs whatever ``KALSHI_HEDGE`` says (the hedge job calls it either way); ``KALSHI_PERPS_UNWIND=0``
    stops it."""
    global _RETIRED, _FLAT_READS
    if safety.staging():  # STAGING=1: no flatten order
        return safety.skipped('kalshi_perps.unwind_cycle', venue=VENUE, trades=[])
    if trading_enabled():
        return {'status': 'off', 'venue': VENUE, 'reason': 'KALSHI_PERPS_TRADE=1: the Kalshi hedge trades instead'}
    if _RETIRED:
        return {'status': 'retired', 'venue': VENUE, 'label': EVIDENCE_LABEL}
    if not unwind_enabled():
        return {'status': 'off', 'venue': VENUE, 'reason': 'KALSHI_PERPS_UNWIND=0: leftover positions are not flattened', 'trades': []}
    perps = perps or Perps()
    if not perps.configured:
        return {'status': 'not_configured', 'venue': VENUE}
    held = {t: q for t, q in perps.positions().items() if abs(q) >= 1}
    if not held:
        resting = perps.resting_hedges()
        if resting and execute:
            _cancel_quotes(perps, execute)
            resting = perps.resting_hedges()
        if resting:
            _FLAT_READS = 0
            return {'status': 'flat', 'venue': VENUE, 'label': EVIDENCE_LABEL, 'resting': len(resting), 'trades': []}
        _FLAT_READS += 1
        if _FLAT_READS >= RETIRE_AFTER:
            _RETIRED = True
            return {'status': 'retired', 'venue': VENUE, 'label': EVIDENCE_LABEL, 'trades': []}
        return {'status': 'flat', 'venue': VENUE, 'label': EVIDENCE_LABEL, 'resting': 0, 'trades': [],
                'flat_reads': _FLAT_READS}
    _FLAT_READS = 0
    by_ticker = {t: prod for prod, t in {**MIRROR_TICKERS, **PERP}.items()}
    tickers = {by_ticker.get(t, t): t for t in held}
    # Target 0 never sizes on price or contract size: ``rebalance`` needs a size and a spot per product only to skip
    # unknown ones (a market read that fails or has no contract_size would otherwise skip the coin, or fail the whole
    # flatten, every minute), and a flatten is exempt from the band, the minimum and the cap.
    sizes = {t: 1.0 for t in held}
    spots = {prod: 1.0 for prod in tickers}
    trades = rebalance(perps, {}, spots, sizes, execute, equity=None, mirror={}, tickers=tickers)
    for t in trades:
        t.update(venue=VENUE, label=EVIDENCE_LABEL, purpose='unwind (Kalshi demo perps retired)')
    return {'status': 'unwinding', 'venue': VENUE, 'label': EVIDENCE_LABEL, 'held': held, 'trades': trades}


# Second venue for the live crypto trend sleeves (INCUBATE on Alpaca): the same coin weights on demo perps,
# each sleeve at the same share of the perps account's equity as it has of the Alpaca account (10% each
# while incubating, the incubation allocation; a killed sleeve drops out). The bet hedge nets inside it,
# each coin stays under 1x equity and orders under MIN_NOTIONAL are skipped, so a small perps account
# may carry little of it. Coins whose DEMO funding costs our side abnormally are skipped (on 2026-09-25
# demo BTC funding ran 0.62%/8h, ~84x production), because the demo P&L would be mostly an artefact.
FUNDING_GUARD = 0.001  # skip a coin when our side pays more than 0.1% per 8 hours on average
FUNDING_REENTER = 0.0005  # and take a coin not held back only below 0.05%/8h (no flapping at the line)
MIRROR_TICKERS = {f'{c}-USD': f'KX{c}PERP1' for c in
                  ('BTC', 'ETH', 'SOL', 'XRP', 'DOGE', 'ADA', 'AAVE', 'BCH', 'DOT', 'LINK', 'LTC', 'UNI', 'HYPE', 'NEAR', 'SUI', 'XLM', 'HBAR')}
NAMES.update({t: f"{p.split('-')[0]} perpetual" for p, t in MIRROR_TICKERS.items() if t not in NAMES})
_FUNDING: dict[str, tuple[float, float | None]] = {}


def demo_funding(perps: 'Perps', ticker: str) -> float | None:
    """Average demo funding per 8h over the last 9 intervals (cached for an hour)."""
    hit = _FUNDING.get(ticker)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    try:
        rates = perps.k.get(f'/margin/funding_rates/historical?ticker={ticker}').get('funding_rates', [])[:9]
        avg = sum(float(r['funding_rate']) for r in rates) / len(rates) if rates else None
    except Exception:
        avg = None
    _FUNDING[ticker] = (time.time(), avg)
    return avg


def mirror_weights(journal: dict) -> dict[str, float]:
    """Each coin's share of the Alpaca strategy account's equity held by the live crypto sleeves, so the
    perps account carries each sleeve at its own allocation (10% each while it incubates)."""
    runs = [r for r in (journal.get('runs') or []) if isinstance(r, dict) and r.get('equity')]
    # The crypto session's own equity: on a demo venue (CRYPTO_VENUE, ADR 0010) it is that account's, not Alpaca's, and
    # the US sessions' runs would swing the weights between the two. On Alpaca any run stands in when no crypto session
    # has run yet (one account); on another venue nothing does, so the mirror waits for its first session there.
    from lab.trading.live import CRYPTO_VENUE
    equity = next((r['equity'] for r in reversed(runs) if r.get('session') == 'crypto'), None)
    if not equity and CRYPTO_VENUE == 'alpaca':
        equity = next((r['equity'] for r in reversed(runs)), None)
    if not equity:
        return {}
    weights: dict[str, float] = {}
    for sl in journal.get('sleeves', {}).values():
        if sl.get('kind') == 'crypto':
            for sym, usd in (sl.get('notional') or {}).items():
                product = sym.replace('/', '-')
                weights[product] = weights.get(product, 0.0) + usd / equity
    return weights


def mirror_plan(perps: 'Perps', journal: dict, equity: float | None, spots: dict[str, float],
                held: dict[str, float] | None = None) -> tuple[dict, dict, dict]:
    """Coins to hold per product, the tickers used, and why any coin was skipped."""
    coins, tickers, skipped = {}, {}, {}
    if not equity:
        return coins, tickers, skipped
    for product, w in mirror_weights(journal).items():
        ticker = MIRROR_TICKERS.get(product)
        if not ticker or not w:
            continue
        funding = demo_funding(perps, ticker)
        limit = FUNDING_GUARD if (held or {}).get(ticker) else FUNDING_REENTER
        if funding is not None and funding * (1 if w > 0 else -1) > limit:  # the side we hold pays
            skipped[product] = f'demo funding {funding:.3%}/8h is abnormal'
            continue
        if product not in spots:
            continue
        coins[product] = equity * w / spots[product]
        tickers[product] = ticker
    return coins, tickers, skipped


_MARKETS: dict[str, tuple[float, dict]] = {}


def hedge_cycle(execute: bool = True, now: datetime | None = None) -> dict:
    """One minute of hedging: real Kalshi crypto positions -> exposure -> perp trades."""
    if safety.staging():  # STAGING=1: no hedge order, whatever KALSHI_PERPS_TRADE says
        return safety.skipped('kalshi_perps.hedge_cycle', venue=VENUE, trades=[])
    from lab.scanners import engine as scanners
    now = now or datetime.now(timezone.utc)
    demo, perps = Kalshi('demo'), Perps()
    if not (demo.configured and perps.configured):
        return {'status': 'not_configured'}
    every = demo.positions()
    positions = [p for p in every if p['ticker'].split('-')[0] in SERIES_PRODUCT]
    from lab.predmarkets import kalshi_trader
    con = scanners._db()
    try:  # never re-hedge on a stale read that does not show the bot's crypto bets (PR #107); their markets close hourly/daily
        unseen = [t for t in kalshi_trader.unconfirmed_bets(con, demo, every, now) if t.split('-')[0] in SERIES_PRODUCT]
    except Exception as e:  # the bot's own record unreadable: whether a crypto bet is unseen is unknown, so hold
        unseen = [f'unknown: {type(e).__name__}']
    finally:
        con.close()
    if not getattr(demo, 'positions_confirmed', True) or unseen:
        # Held means the position stays as it is: a previous cycle's resting maker quote could still fill and move it,
        # so our own quotes are cancelled first (Astra, PR #107), and a cancel that may not have landed is reported.
        return {'status': 'held', 'reason': 'Kalshi demo positions read not trusted (stale snapshot): hedges left as they are',
                'unseen': unseen, 'quotes': cancel_own_quotes(perps, execute)}
    held_perps = perps.positions()
    from lab.trading import live
    journal = live._journal()
    weights = mirror_weights(journal) if os.environ.get('KALSHI_PERPS_MIRROR', '1') == '1' else {}
    if not positions and not held_perps and not weights:
        _cancel_quotes(perps, execute)
        return {'status': 'flat'}
    markets = {}
    for p in positions:
        hit = _MARKETS.get(p['ticker'])
        if not hit or time.time() - hit[0] > 300:
            try:
                hit = (time.time(), scanners._get(f"{scanners.KALSHI}/markets/{p['ticker']}")['market'])
            except Exception:
                continue
            _MARKETS[p['ticker']] = hit
        markets[p['ticker']] = hit[1]
    con = scanners._db()
    try:
        window = scanners.best_window(con)
    finally:
        con.close()
    held_products = {prod for prod, t in {**MIRROR_TICKERS, **PERP}.items() if held_perps.get(t)}
    products = ({SERIES_PRODUCT[p['ticker'].split('-')[0]] for p in positions} | held_products |
                {prod for prod in weights if prod in MIRROR_TICKERS})
    spots = {}
    for prod in products:
        try:
            spots[prod] = scanners._spot(prod)
        except Exception:
            continue
    sigmas = {prod: scanners._vol_per_minute(prod).get(window) for prod in SERIES_PRODUCT.values() if prod in spots}
    missing: set = set()
    exposure = target_hedges(positions, markets, spots, sigmas, scanners._prob, now, missing)
    try:
        equity = account_view(perps)['equity']
    except Exception:
        equity = None
    if not equity:
        # Without the balance the mirror reads as "hold nothing" (unwinding it) and the 1x cap is off:
        # wait a minute rather than trade on a missing number.
        _cancel_quotes(perps, execute)  # last minute's quotes were sized on numbers we no longer have
        return {'status': 'skipped', 'reason': 'perps balance unavailable', 'exposure': exposure, 'spots': spots, 'trades': []}
    mirror, mirror_tickers, skipped = mirror_plan(perps, journal, equity, spots, held_perps)
    tickers = {**PERP, **mirror_tickers, **{prod: t for prod, t in MIRROR_TICKERS.items() if held_perps.get(t)}}
    sizes = {t: contract_size(perps, t) for t in set(tickers.values())}
    trades = rebalance(perps, exposure, spots, sizes, execute, equity=equity, mirror=mirror, tickers=tickers, hold=missing)
    return {'status': 'ok', 'venue': VENUE, 'label': EVIDENCE_LABEL, 'exposure': exposure, 'mirror': mirror, 'mirror_skipped': skipped,
            'spots': spots, 'trades': trades, **({'held_back': sorted(missing)} if missing else {})}


def cancel_own_quotes(perps: 'Perps', execute: bool) -> dict:
    """Cancel our resting hedge quotes (``lab-hedge-`` client ids) and say how it went: ``{cancelled: [order ids],
    uncertain: [order ids, or 'listing: <error>'], dry_run}``. An uncertain cancel may still be resting and fill."""
    out = {'cancelled': [], 'uncertain': [], 'dry_run': not execute}
    if not execute:
        return out
    try:
        quotes = perps.resting_hedges()
    except Exception as e:
        out['uncertain'].append(f'listing: {type(e).__name__}: {str(e)[:80]}')
        return out
    for o in quotes:
        try:
            perps.cancel(o['order_id'])
            out['cancelled'].append(o['order_id'])
        except Exception:
            out['uncertain'].append(o.get('order_id'))
    return out


def _cancel_quotes(perps: 'Perps', execute: bool) -> None:
    if not execute:
        return
    try:
        for o in perps.resting_hedges():
            perps.cancel(o['order_id'])
    except Exception:
        pass


_SIZES: dict[str, float] = {}


def contract_size(perps: 'Perps', ticker: str) -> float:
    """Coins per contract: fixed per market, so fetched once per process, not every minute for every ticker."""
    if not _SIZES.get(ticker):
        _SIZES[ticker] = float(perps.market(ticker).get('contract_size') or 0)
    return _SIZES[ticker]

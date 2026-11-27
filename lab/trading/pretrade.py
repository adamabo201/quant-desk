"""Deterministic pre-trade checklist for equity orders: the three desk-analyst defects of 2026-10-28/29, as checks.

1. **Price dislocation.** The analyst's NOW idea read a reference price of 130.00 while the quote was bid 143.46 /
   ask 156.45 and the daily bar about -3% (docs/desk/2026-10-28-2035-ideas.json, data branch). A reference price is
   checked against the live mid and the latest daily bar; outside the touch, or further than a threshold in bp,
   blocks.
2. **Session bar lag.** A daily bar series whose last bar is older than the last completed NYSE session (by the repo's
   calendar, ``lab.calendars.nyse``) is one session or more behind the quotes: a signal built on it is stale.
3. **Short-sale restriction.** A new or larger short needs the name shortable and easy to borrow at Alpaca, a
   margin account with shorting enabled, whole shares (Alpaca sells fractional shares long only, so a quarter-size
   pass that rounds to a fraction cannot short), and no SEC Rule 201 restriction: once a stock trades 10% or more
   below its prior close, short sales are restricted for the rest of that day and the whole next session (a short then
   may only be priced above the national best bid; a market or marketable order is not), so it blocks.
4. **ADR 0019 short limits (OD3).** An order that opens or enlarges a short on the strategy account is withheld, never
   trimmed, unless the book after it keeps net exposure at or above -25% of equity, short gross at or below 50%, and
   the name's short at or below 10% of equity and 1% of its 20-day ADV in shares (``short_limits``, wired into
   ``lab/trading/live.py`` before the per-order ceiling).

``checklist`` runs every check that applies to an order and returns one verdict: ``allowed`` is false when any check
blocks, and a check that cannot run for lack of data is ``unknown``, which blocks an entry (fail closed, as the
crypto guards hold a buy unless the price is fresh). An exit is never held: a pure reduction is always allowed and its
checks are only reported, as AGENTS.md's daily-loss rule lets reductions through. It is pure (no clock, network or file). ``snapshot_check`` is wired into
``lab/trading/live.py`` (the AI sleeve's booking) and ``lab/analyst/documents.py`` (an ideas post checked against ``market``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from lab.calendars import nyse as nyse_calendar

NY = ZoneInfo('America/New_York')
DISLOCATION_BP = 300.0     # a reference this far from the mid is not the market's price
BAR_DISLOCATION_BP = 2500.0  # from the latest daily close: wider than any normal day, an earnings gap included
OUTSIDE_TOUCH_BP = 5.0      # tolerance outside bid/ask (prints at the touch round to the cent)
OUTSIDE_BAR_BP = 50.0       # tolerance outside the same session's daily low-high (feeds differ by a few ticks)
WIDE_SPREAD_BP = 200.0     # a quote this wide is a thin book (extended hours): warn, the mid is not reliable
QUOTE_MAX_AGE_S = 15 * 60  # a quote older than this is stale
RULE_201_DROP = 0.10       # SEC Rule 201: a 10% decline from the prior close triggers the restriction
STATUSES = ('pass', 'warn', 'block', 'unknown')
# ADR 0019 OD3: the strategy account's short limits, as fractions of equity (the per-name ADV limit: of 20-day ADV, in shares)
SHORT_NET_MIN = -0.25
SHORT_GROSS_MAX = 0.50
SHORT_NAME_EQUITY_MAX = 0.10
SHORT_NAME_ADV_MAX = 0.01
ADV_SESSIONS = 20


@dataclass
class Check:
    name: str
    status: str
    reason: str
    detail: dict = field(default_factory=dict)

    def view(self) -> dict:
        return {'name': self.name, 'status': self.status, 'reason': self.reason, **({'detail': self.detail} if self.detail else {})}


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _bp(a: float, b: float) -> float:
    return 1e4 * (a - b) / b


# ------------------------------------------------------------------ 1. price dislocation

def price_dislocation(reference, bid, ask, bar_close=None, *, quote_age_s=None, bar_low=None, bar_high=None,
                      max_bp: float = DISLOCATION_BP, max_bar_bp: float = BAR_DISLOCATION_BP,
                      tolerance_bp: float = OUTSIDE_TOUCH_BP, bar_tolerance_bp: float = OUTSIDE_BAR_BP,
                      wide_spread_bp: float = WIDE_SPREAD_BP, max_age_s: float = QUOTE_MAX_AGE_S) -> Check:
    """Is ``reference`` (the price an idea, a signal or a size is computed from) the market's price? Blocks when it
    is outside ``[bid, ask]`` by more than ``tolerance_bp``, outside ``[bar_low, bar_high]`` (pass them only for the
    quote's own session: before the open a gap legitimately leaves yesterday's range) by more than
    ``bar_tolerance_bp``, further than ``max_bp`` from the mid, or further than ``max_bar_bp`` from the latest daily
    close; warns on a spread wider than ``wide_spread_bp``; ``unknown`` without a
    valid, fresh two-sided quote."""
    ref, b, a, close = _num(reference), _num(bid), _num(ask), _num(bar_close)
    if ref is None or ref <= 0:
        return Check('price_dislocation', 'unknown', 'no reference price')
    if b is None or a is None or not 0 < b <= a:
        return Check('price_dislocation', 'unknown', 'no valid two-sided quote', {'bid': b, 'ask': a})
    age = _num(quote_age_s)
    if age is not None and age > max_age_s:
        return Check('price_dislocation', 'unknown', f'quote is {age / 60:.0f} min old', {'quote_age_s': age})
    mid = (a + b) / 2
    spread = _bp(a, b)
    d = {'reference': ref, 'bid': b, 'ask': a, 'mid': round(mid, 6), 'from_mid_bp': round(_bp(ref, mid), 2),
         'spread_bp': round(spread, 2)}
    if close is not None and close > 0:
        d['from_bar_bp'] = round(_bp(ref, close), 2)
    lo, hi = b * (1 - tolerance_bp / 1e4), a * (1 + tolerance_bp / 1e4)
    if not lo <= ref <= hi:
        return Check('price_dislocation', 'block', f'reference {ref:g} is outside the quote {b:g} / {a:g}', d)
    low, high = _num(bar_low), _num(bar_high)
    if low is not None and high is not None and 0 < low <= high:
        d.update(bar_low=low, bar_high=high)
        if not low * (1 - bar_tolerance_bp / 1e4) <= ref <= high * (1 + bar_tolerance_bp / 1e4):
            return Check('price_dislocation', 'block', f'reference {ref:g} is outside the daily bar {low:g} - {high:g}', d)
    if abs(d['from_mid_bp']) > max_bp:
        return Check('price_dislocation', 'block', f"reference is {d['from_mid_bp']:+.0f} bp from the mid", d)
    if 'from_bar_bp' in d and abs(d['from_bar_bp']) > max_bar_bp:
        return Check('price_dislocation', 'block', f"reference is {d['from_bar_bp']:+.0f} bp from the latest daily close", d)
    if spread > wide_spread_bp:
        return Check('price_dislocation', 'warn', f'spread {spread:.0f} bp: a thin book, the mid is not reliable', d)
    return Check('price_dislocation', 'pass', 'reference agrees with the quote', d)


# ------------------------------------------------------------------ 2. session bar lag

def is_session(d: date) -> bool:
    """A NYSE trading day by the repo's calendar (weekday, not a listed closure)."""
    return d.weekday() < 5 and d.isoformat() not in nyse_calendar.HOLIDAYS


def previous_session(d: date) -> date:
    d -= timedelta(days=1)
    while not is_session(d):
        d -= timedelta(days=1)
    return d


def last_completed_session(at: datetime) -> date:
    """The newest session whose regular close (16:00 ET, 13:00 on an early close) is at or before ``at``."""
    local = at.astimezone(NY)
    d = local.date()
    if is_session(d):
        h, m = nyse_calendar.close_time(d)
        if local.time() >= time(h, m):
            return d
    return previous_session(d)


SESSION_OPEN = time(9, 30)  # the NYSE regular open, the same on an early close


def last_opened_session(at: datetime) -> date:
    """The newest session whose regular open (09:30 ET) is at or before ``at``: today from the bell, else the
    previous session (before the bell, on a weekend or a holiday)."""
    local = at.astimezone(NY)
    d = local.date()
    return d if is_session(d) and local.time() >= SESSION_OPEN else previous_session(d)


def print_current(t, now: datetime) -> bool:
    """Is a stock print taken at ``t`` (an Alpaca timestamp) the current price at ``now``? True when it is on or after
    the New York date of the newest session that has opened (``last_opened_session``): from the bell a print must be
    today's, so yesterday's close does not stand for today's price; before the bell, overnight and over a weekend the last
    session's prints (its after-hours too) are current, so a Friday close is not stale on Saturday. A print with no
    readable time is not current. Never raises."""
    at = _stamp(t)
    return bool(at) and at.astimezone(NY).date() >= last_opened_session(now)


def bar_lag(last_bar: date | str | None, at: datetime | None) -> Check:
    """Does the daily bar series reach the last completed session as of ``at`` (the quote's time)? Blocks when it
    lags by one session or more (a signal on it is a session stale); ``unknown`` without a bar date, a time, or a
    calendar for the year."""
    if at is None or at.tzinfo is None:
        return Check('bar_lag', 'unknown', 'no timezone-aware quote time')
    if isinstance(last_bar, str):
        try:
            last_bar = date.fromisoformat(last_bar[:10])
        except ValueError:
            last_bar = None
    if not isinstance(last_bar, date):
        return Check('bar_lag', 'unknown', 'no last bar date')
    if isinstance(last_bar, datetime):
        last_bar = last_bar.date()
    local_day = at.astimezone(NY).date()
    if not (nyse_calendar.covers(local_day) and nyse_calendar.covers(last_bar)):
        return Check('bar_lag', 'unknown', f'the NYSE calendar does not cover {local_day.year}')
    want = last_completed_session(at)
    d = {'last_bar': last_bar.isoformat(), 'expected': want.isoformat()}
    if last_bar > want:
        return Check('bar_lag', 'warn', 'the last bar is a session still in progress (partial bar)', d)
    lag, day = 0, want
    while day > last_bar:
        lag += 1
        day = previous_session(day)
    d['sessions_behind'] = lag
    if lag:
        return Check('bar_lag', 'block', f"daily bars lag the quote by {lag} session{'s' if lag > 1 else ''}", d)
    return Check('bar_lag', 'pass', 'daily bars are current', d)


# ------------------------------------------------------------------ 3. short-sale restriction

def rule_201(prior_close, low_today, on: date, triggered_on: date | None = None) -> tuple[bool | None, str]:
    """(restricted, why) under SEC Rule 201 on session ``on``: restricted if today's low is 10% or more under the
    prior close, or if the restriction was triggered on the previous session (``triggered_on``; it lasts the rest of
    that day and all of the next). None when neither the prices nor a known trigger can tell."""
    if triggered_on is not None:
        if triggered_on == on:
            return True, f'Rule 201 triggered today ({on.isoformat()})'
        if is_session(on) and previous_session(on) == triggered_on:
            return True, f'Rule 201 triggered on the previous session ({triggered_on.isoformat()})'
    pc, low = _num(prior_close), _num(low_today)
    if pc is None or pc <= 0 or low is None or low <= 0:
        return (False, 'no Rule 201 trigger known') if triggered_on is not None else (None, 'no prior close or low')
    drop = 1 - low / pc
    if drop >= RULE_201_DROP - 1e-12:
        return True, f'down {drop:.1%} from the prior close: Rule 201 restricts shorts today and the next session'
    return False, f'down {max(drop, 0):.1%} from the prior close: below the Rule 201 trigger'


def short_restriction(qty, *, asset: dict | None, account: dict | None, prior_close=None, low_today=None,
                      on: date | None = None, ssr_triggered_on: date | None = None, marketable: bool = True) -> Check:
    """May this order open or enlarge a short of ``qty`` shares? (module doc, item 3). ``asset`` is Alpaca's
    ``/v2/assets/{symbol}`` (``shortable``, ``easy_to_borrow``, ``marginable``, ``fractionable``), ``account`` its
    ``/v2/account`` (``shorting_enabled``, ``multiplier``). A non-marketable limit priced above the bid is the only
    order Rule 201 lets through; ``marketable=False`` declares that."""
    q = _num(qty)
    if q is None or q <= 0:
        return Check('short_restriction', 'block', 'size_zero: no whole share to short', {'qty': qty})
    whole = math.floor(q + 1e-9)
    d: dict = {'qty': q, 'whole_shares': whole}
    if abs(q - whole) > 1e-9:
        if whole < 1:
            return Check('short_restriction', 'block', f'size_zero: {q:g} shares rounds to no whole share; '
                         'fractional shares cannot be sold short', d)
        return Check('short_restriction', 'block', f'fractional short ({q:g}): resize to {whole} whole shares', d)
    if not isinstance(asset, dict) or asset.get('error'):
        return Check('short_restriction', 'unknown', 'no asset record', d)
    if not isinstance(account, dict) or account.get('error'):
        return Check('short_restriction', 'unknown', 'no account record', d)
    if not asset.get('shortable'):
        return Check('short_restriction', 'block', 'not shortable at Alpaca', d)
    if not asset.get('easy_to_borrow'):
        return Check('short_restriction', 'block', 'hard to borrow at Alpaca', d)
    if asset.get('marginable') is False:
        return Check('short_restriction', 'block', 'not marginable at Alpaca', d)
    if account.get('shorting_enabled') is False:
        return Check('short_restriction', 'block', 'shorting is disabled on the account', d)
    mult = _num(account.get('multiplier'))
    if mult is not None and mult < 2:
        return Check('short_restriction', 'block', 'a cash account (multiplier < 2) cannot short', d)
    if on is None:
        return Check('short_restriction', 'unknown', 'no session date for Rule 201', d)
    restricted, why = rule_201(prior_close, low_today, on, ssr_triggered_on)
    d['rule_201'] = why
    if restricted is None:
        return Check('short_restriction', 'unknown', why, d)
    if restricted and marketable:
        return Check('short_restriction', 'block', why, d)
    if restricted:
        return Check('short_restriction', 'warn', why + '; a limit above the national best bid only', d)
    return Check('short_restriction', 'pass', 'shortable, easy to borrow, margin account, no Rule 201', d)


# ------------------------------------------------------------------ 4. ADR 0019 short limits

def short_limits(orders, positions, equity, adv20, prices) -> dict[str, dict]:
    """The orders of one batch that ADR 0019's short limits withhold, ``{symbol: {'limit', 'reason', ...}}`` (module
    doc, item 4). ``orders`` are ``{'symbol', 'side', 'qty'}`` (at most one per symbol, qty unsigned), ``positions``
    the account's signed shares, ``adv20`` the 20-day average daily volume in shares, ``prices`` a mark per symbol.

    Only an order that takes the position below ``min(held, 0)`` (opens or enlarges a short) is judged; any other order
    (a reduction, a cover, a long) always passes and is never named. The book the account limits are judged on never
    counts an order before it fills in the book's favour: a name's long is the smaller of the held and the post-order
    long, its short the larger of the held and the post-order short. Short openers are judged one at a time in symbol
    order, each on the book with the openers already passed. A missing equity, price or ADV withholds (fail closed):
    ``equity_unknown``, ``price_unknown``, ``adv_unknown``. Pure: no clock, network or file."""
    eq = _num(equity)
    held = {s: _num(q) or 0.0 for s, q in (positions or {}).items()}
    post = dict(held)
    for o in orders or []:
        q = abs(_num(o.get('qty')) or 0.0)
        post[o['symbol']] = post.get(o['symbol'], 0.0) + (q if o.get('side') == 'buy' else -q)
    openers = sorted(s for s, q in post.items() if q < min(held.get(s, 0.0), 0.0))
    book = {s: min(held.get(s, 0.0), 0.0) if s in openers else max(0.0, min(held.get(s, 0.0), q)) + min(held.get(s, 0.0), q, 0.0)
            for s, q in post.items()}
    px = {s: _num((prices or {}).get(s)) for s in post}
    out: dict[str, dict] = {}
    for s in openers:
        want = post[s]
        d = {'held': held.get(s, 0.0), 'after': want, 'equity': eq, 'price': px[s], 'adv20': _num((adv20 or {}).get(s))}
        if eq is None or eq <= 0:
            out[s] = {'limit': 'equity_unknown', 'reason': 'no account equity to judge the short limits on', **d}
            continue
        unpriced = sorted(n for n, q in {**book, s: want}.items() if q and not (px[n] or 0) > 0)
        if unpriced:
            out[s] = {'limit': 'price_unknown', 'reason': f"no mark for {', '.join(unpriced)}", **d}
            continue
        name_usd = -want * px[s]
        if name_usd > SHORT_NAME_EQUITY_MAX * eq + 1e-6:
            out[s] = {'limit': 'name_equity', 'reason': f'the short is ${name_usd:,.0f}, {name_usd / eq:.1%} of equity, '
                      f'over {SHORT_NAME_EQUITY_MAX:.0%}', **d}
            continue
        if not (d['adv20'] or 0) > 0:
            out[s] = {'limit': 'adv_unknown', 'reason': f'no {ADV_SESSIONS}-day average daily volume', **d}
            continue
        if -want > SHORT_NAME_ADV_MAX * d['adv20'] + 1e-9:
            out[s] = {'limit': 'name_adv', 'reason': f"the short is {-want:g} shares, {-want / d['adv20']:.2%} of the "
                      f'{ADV_SESSIONS}-day ADV, over {SHORT_NAME_ADV_MAX:.0%}', **d}
            continue
        trial = {**book, s: want}
        gross = sum(-q * px[n] for n, q in trial.items() if q < 0)
        net = sum(q * px[n] for n, q in trial.items() if q)
        d.update(short_gross=round(gross / eq, 6), net=round(net / eq, 6))
        if gross > SHORT_GROSS_MAX * eq + 1e-6:
            out[s] = {'limit': 'short_gross', 'reason': f'short gross would be {gross / eq:.1%} of equity, over '
                      f'{SHORT_GROSS_MAX:.0%}', **d}
            continue
        if net < SHORT_NET_MIN * eq - 1e-6:
            out[s] = {'limit': 'net', 'reason': f'net exposure would be {net / eq:.1%} of equity, under {SHORT_NET_MIN:.0%}', **d}
            continue
        book = trial
    return out


# ------------------------------------------------------------------ the checklist

@dataclass
class Intent:
    """One proposed equity order. ``opens_short``: the order opens or enlarges a short (the sell beyond the current
    long); ``reduces``: it only reduces an existing position (an exit), which no unknown may block."""
    symbol: str
    side: str
    qty: float
    reference: float | None
    opens_short: bool = False
    reduces: bool = False
    marketable: bool = True


@dataclass
class Market:
    bid: float | None = None
    ask: float | None = None
    quote_at: datetime | None = None
    last_bar: date | str | None = None
    bar_close: float | None = None
    prior_close: float | None = None
    low_today: float | None = None
    ssr_triggered_on: date | None = None
    asset: dict | None = None
    account: dict | None = None


def checklist(intent: Intent, market: Market, now: datetime | None = None) -> dict:
    """Every check that applies to ``intent``, and the verdict (module doc). ``now`` dates the quote's age; without it
    the quote's age is not checked."""
    age = (now - market.quote_at).total_seconds() if now and market.quote_at else None
    checks = [price_dislocation(intent.reference, market.bid, market.ask, market.bar_close, quote_age_s=age),
              bar_lag(market.last_bar, market.quote_at or now)]
    if intent.opens_short:
        on = (market.quote_at or now).astimezone(NY).date() if (market.quote_at or now) else None
        checks.append(short_restriction(intent.qty, asset=market.asset, account=market.account,
                                        prior_close=market.prior_close, low_today=market.low_today, on=on,
                                        ssr_triggered_on=market.ssr_triggered_on, marketable=intent.marketable))
    exit_only = intent.reduces and not intent.opens_short  # an exit is reported on, never held
    blocking = [] if exit_only else [c for c in checks if c.status in ('block', 'unknown')]
    return {'symbol': intent.symbol, 'side': intent.side, 'qty': intent.qty, 'allowed': not blocking,
            'blocked_by': [c.name for c in blocking], 'reasons': [f'{c.name}: {c.reason}' for c in blocking],
            'checks': [c.view() for c in checks]}


# ------------------------------------------------------------------ Alpaca snapshots (what lab.desk.intel serves)

def _stamp(s) -> datetime | None:
    if not isinstance(s, str) or 'T' not in s:
        return None
    text = s.strip().replace('Z', '+00:00')
    if '.' in text:  # Alpaca writes nanoseconds; fromisoformat takes at most six fractional digits
        head, _, rest = text.partition('.')
        digits = len(rest) - len(rest.lstrip('0123456789'))
        text = f'{head}.{rest[:digits][:6].ljust(6, "0")}{rest[digits:]}'
    try:
        t = datetime.fromisoformat(text)
    except ValueError:
        return None
    return t if t.tzinfo else None


def has_history(snap: dict | None) -> bool:
    """True when an Alpaca stock snapshot carries a previous session's close (``prevDailyBar.c`` above zero). A
    first-day listing has none: no completed session, no prior close for Rule 201 (#3062). Never raises."""
    prev = (snap.get('prevDailyBar') if isinstance(snap, dict) else None) or {}
    try:
        return float(prev.get('c') or 0) > 0
    except (TypeError, ValueError):
        return False


def snapshot_check(snap: dict | None, now: datetime, reference=None) -> dict:
    """One Alpaca stock snapshot's latest trade (or ``reference``, a price quoted elsewhere, such as an idea's) against
    its own quote and daily bar (``price_dislocation``; the bar's low-high only when the bar is the quote's New York
    session), and its
    Rule 201 state from the daily bar's low against the previous close: ``{status, reason, ssr}``. A served price whose
    status is not ``pass`` is not the market's price (an extended-hours print against a thin IEX quote: NOW, 130.00
    against 143.46 / 156.45 on 2026-10-28). ``ssr`` is True, False or None (unknown). Never raises."""
    snap = snap if isinstance(snap, dict) else {}
    q, t = snap.get('latestQuote') or {}, snap.get('latestTrade') or {}
    bar, prev = snap.get('dailyBar') or {}, snap.get('prevDailyBar') or {}
    qt, bar_t = _stamp(q.get('t')), _stamp(bar.get('t'))
    same = bool(qt and bar_t and qt.astimezone(NY).date() == bar_t.astimezone(NY).date())
    c = price_dislocation(t.get('p') if reference is None else reference, q.get('bp'), q.get('ap'), bar.get('c'),
                          quote_age_s=(now - qt).total_seconds() if qt else None,
                          bar_low=bar.get('l') if same else None, bar_high=bar.get('h') if same else None)
    ssr, _ = rule_201(prev.get('c'), bar.get('l'), bar_t.astimezone(NY).date()) if bar_t else (None, '')
    return {'status': c.status, 'reason': c.reason, 'ssr': ssr}

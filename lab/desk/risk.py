"""The book's risk, for the Desk (expert critique round 3, rank 8: R3-PPX-02, R3-TV-06, R3-BB-10; round 4, ranks 3 and 4:
R4-BB-08, R4-PPX-07, R4-TV-03, R4-PPX-08, R4-BB-04, R4-TV-04, R4-PPX-04). Display only: nothing here places, sizes, stops
or cancels an order, and no order path reads it.

Before, /api/desk served no volatility, VaR, beta, correlation or concentration figure: the only risk numbers were the
drawdown against each kill rule and the % distance to a stop. The market read served ``atr_pct`` for 15 instruments, so
the 20 basket alts ($5.9k) had none.

``build(account, bars, now, plan)`` turns the Alpaca strategy account (the account job's value: ``positions`` with their
owners, qty and marks, ``sleeves`` with their targets, ``account.equity``), daily bars of every held or planned symbol and
the served plan (the preview job's value) into the view below. The scheduler's ``risk`` display job
(terminal/scheduler.py) runs ``refresh`` hourly, again on the first pass whose account read holds other positions
(symbol -> qty) than its last run used: a session's or a stop's fill (round 4, rank 4), and again on the first pass
after a class completes a session its last run did not reach (``sessions_through``: an NYSE session's bar has settled
``lab.desk.regime.BAR_SETTLE['nyse']`` (20 minutes) after its close, a coin's UTC day ``SIP_DELAY`` after midnight UTC).
``refresh`` first fetches the bars (``fetch_bars``: one request per asset class), or reuses the last read when it still
holds every symbol and its completed sessions (``reusable``). terminal/service.py serves the value as ``book.risk``.

Scope: the paper Alpaca positions only (``SCOPE_NOTE``). The demo legs, the OKX and Bybit demo perps, the Kalshi demo bets
and the retired Kalshi demo perps, are demo money (``book.demo_usd``) and are not in any figure here.

Valuation (round 4, rank 4). A coin is valued at the broker's last trade (``mark_basis`` 'crypto_last'). A share inside
NYSE regular hours is valued at the broker's last trade ('last_trade'); outside them at the official close of the last
closed session, the SIP daily bar this job already reads (``qty x close``, 'session_close'), not at an extended-hours
print (VNQ read 89.88 after hours on 2026-10-08 against a close of about 89.35). One gap remains: from the close until
that session's bar has settled (``sessions_through``: 20 minutes, the market read's ``BAR_SETTLE['nyse']``), or for a
share without that bar, the only price is the broker's last trade, which may be an extended-hours print, so it is
labelled 'extended_hours_last', never 'last_trade'. The scheduler runs the job again on the first pass after the bar
has settled, so a run inside that gap is superseded 20 minutes after the close, not at the next hourly run.

Method (``METHOD_NOTE``). Returns are close-to-close daily returns of completed bars on one session grid: the last
``WINDOW`` + 1 dates SPY has a bar for (NYSE sessions; without SPY's bars, every date any symbol has), a crypto coin
measured between the same dates (so its Friday-to-Monday return holds the weekend). The grid ends on the last date every
class has completed (``window.through``): a coin's UTC day ends at 00:00 UTC, four hours after the NYSE close, so from
the close to midnight UTC the latest session is left out (``window.excluded``) rather than measured against a coin price
carried onto it (round 4, rank 3: every coin's 2026-10-07 -> 10-08 return entered the covariance as exactly 0). Each
symbol's price on a grid date is its last close at or before it, at most ``MAX_GAP`` days earlier (a holiday, a coin's
day without a trade). ``Σ`` is the sample covariance (n - 1) of those ``WINDOW`` returns; ``u`` the signed dollar
positions.

* ``vol_1d_usd = sqrt(u'Σu)``; ``var95_1d_usd = Z95 x vol_1d_usd``: parametric, zero mean, normal;
  ``es97_5_1d_usd = ES975 x vol_1d_usd`` (normal expected shortfall at 97.5%, 2.338 sigma);
  ``hist_worst_1d_usd``: the largest one-day loss of today's positions over the window's ``WINDOW`` returns (a loss,
  positive like the VaR), on ``hist_worst_date``.
* ``beta_spy`` / ``beta_btc`` / ``beta_tlt``: ``β_i = cov(i, ref) / var(ref)``; the book's dollar beta ``Σ u_i β_i``
  (``beta_spy_usd`` / ``beta_btc_usd``) over the book's equity, or over a sleeve's ``capital``. A position whose 60-day
  beta to SPY, BTC or TLT exceeds ``BETA_UNSTABLE`` in size is flagged ``beta_unstable`` (ADA 3.10, AVAX 3.39 to SPY).
* ``classes[].risk_1d_usd``: the class's Euler contribution to the book's vol, ``Σ_class u_i (Σu)_i / vol``; the classes
  add up to ``book.vol_1d_usd`` and ``share`` is the part of it (a hedging class is negative).
* ``positions[].risk_1d_usd``: the position's own 1-sigma day, ``|usd| x vol_1d``.
* ``scenarios``: a factor (SPY, BTC, TLT) shocked, each position moved by its 60-day beta to it times the shock: every
  position ('beta', named '... (all positions via 60-day beta)'), or only the factor's own class ('beta_own_class',
  '... (US equity only, via 60-day beta)'). ``by_class`` splits ``pnl_usd`` by asset class (it adds up to it): the
  round-3 'equities −3%' of −$829.60 was −$525.19 of crypto through the coins' betas to SPY.
* ``replays`` (only when the caller passes a ``replays`` cache: the scheduler's job): each ``REPLAYS`` day on today's
  positions, every position moved by its own close-to-close return that day (``replay``, ``REPLAY_NOTE``): ``{name,
  date, pnl_usd, covered_pnl_usd, covered_share, by_class, uncovered}``; ``pnl_usd`` null while a position had no bar
  that day. The days' returns are history, read once per symbol (``replay_returns``); ``replay_errors`` names a failed
  read, retried next run.
* ``horizons.to_us_open``: the hours to the next NYSE open (``at``) and the crypto book's 95% VaR over them, from the
  coins' own calendar-day vol (every UTC day through their last completed one, ``horizons.crypto_grid``;
  ``horizons.crypto_vol_1d_usd``) x sqrt(hours / 24). ``crypto_var95_post_plan_usd`` holds the current coins until the
  plan's crypto session (``crypto_session_at``, when it falls before the open) and the post-plan coins
  (``crypto_vol_1d_post_plan_usd``) after it: ``Z95 x sqrt((vol_now² x h_before + vol_post² x h_after) / 24)``.
* ``post_plan``: the book after the served plan's orders still ahead (the crypto session's and the next US session's):
  each order priced at the position's mark (above), a symbol not held at its latest daily close or the plan's own close,
  never at a price <= 0 (``unpriced`` then, and no total). Its ``var95_1d_usd`` is on the same covariance. A crypto
  block without a plan (``regime.crypto_unavailable``, e.g. waiting for the venue baseline) is named in
  ``crypto_unavailable`` and nulls every total and the post-plan crypto vol and VaR: its orders are unknown.

A symbol without enough bars is never zero risk. It is listed in ``coverage.uncovered`` with why (``no_bars``,
``short_history``, or ``no_market_value``), and its own row's vol, risk and betas are null (its ATR needs only its own
``ATR_DAYS`` + 1 bars). So is every figure it feeds:
its sleeve's, its class's, the book's vol, VaR, ES, worst day and betas, and every scenario part it is in (a partial sum
is not the total). A benchmark without bars (SPY, BTC, TLT) nulls the betas and the scenarios on it. ``top5_pct_equity``
needs no bars.

The view (``build``):

    {as_of, bars_through, window: {returns, first, last, grid, through: {stocks, crypto}, excluded, rule}, scope, method,
     coverage: {positions, with_bars, uncovered: [{symbol, usd, reason}]},
     positions: [{symbol, asset_class, usd, mark, mark_basis, mark_session, vol_1d, vol_60d, atr_pct, risk_1d_usd,
                  beta_spy, beta_btc, beta_tlt, beta_unstable}],
     classes: [{asset_class, usd, gross_usd, risk_1d_usd, share, uncovered}],
     sleeves: [{sleeve, usd, gross_usd, capital_usd, vol_1d_usd, var95_1d_usd, beta_spy, beta_btc, uncovered}],
     book: {equity_usd, usd, gross_usd, vol_1d_usd, var95_1d_usd, es97_5_1d_usd, hist_worst_1d_usd, hist_worst_date,
            beta_spy, beta_btc, beta_spy_usd, beta_btc_usd, top5_pct_equity, top5},
     scenarios: [{name, factor, shock, transmission, applies_to, pnl_usd, by_class: [{asset_class, pnl_usd}], uncovered}],
     horizons: {crypto_vol_1d_usd, crypto_vol_1d_post_plan_usd, crypto_grid: {returns, first, last, grid},
                to_us_open: {at, hours, crypto_var95_usd, crypto_var95_post_plan_usd, crypto_session_at}},
     post_plan: null | {plan_at, sessions: {us, crypto}, orders: {us, crypto}, usd, gross_usd, crypto_usd, vol_1d_usd,
                        var95_1d_usd, uncovered, unpriced, crypto_unavailable}}

Units: every ``*_usd`` in dollars (2 decimals); ``vol_1d`` the daily standard deviation and ``vol_60d`` it annualized
(x sqrt(252) on the session grid, sqrt(365) on a calendar grid), ``atr_pct`` the ``ATR_DAYS``-day average true range over
the last close, ``share``, ``top5_pct_equity`` and ``shock`` all fractions, not percent (``atr_pct`` here is a fraction;
the market read serves its own ``atr_pct`` in percent); ``hours`` in hours (2 decimals). ``refresh`` adds ``sources``:
per asset class the feed used, the request's ``end``, the completed session it reads through, ``read_at`` (when the
bars were read: earlier than ``as_of`` when a run reused them), ``window_last`` (the window's end, earlier than
``through`` while another class lags) and an error when the read failed (its positions then read uncovered).
"""
from __future__ import annotations

import json
import math
import statistics
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from statistics import NormalDist
from zoneinfo import ZoneInfo

from lab.desk import book

ALPACA_DATA = 'https://data.alpaca.markets'
WINDOW = 60                 # daily returns in the covariance
ATR_DAYS = 20               # as the market read's ATR (lab.desk.regime.atr_pct)
MAX_GAP = 4                 # days a symbol's last close may lie before a grid date (a holiday; never a missing month)
LOOKBACK_DAYS = 130         # calendar days of bars requested: 60 NYSE sessions plus holidays and the ATR's 21 bars
SIP_DELAY = timedelta(minutes=15)  # Alpaca's basic plan refuses SIP data newer than this; the request ends there
TIMEOUT = 10                # seconds per request
PAGES = 10                  # pages per request at most (10,000 bars a page: never reached for about 40 symbols)
Z95 = NormalDist().inv_cdf(0.95)
ES_LEVEL = 0.975
ES975 = NormalDist().pdf(NormalDist().inv_cdf(ES_LEVEL)) / (1 - ES_LEVEL)  # normal expected shortfall, in sigmas: 2.338
BETA_UNSTABLE = 2.0         # |60-day beta| above this is flagged: 60 noisy returns, not a stable transmission
NY = ZoneInfo('America/New_York')
US_OPEN = (9, 30)           # New York time of the NYSE open
SPY, BTC, TLT = 'SPY', 'BTCUSD', 'TLT'
BENCHMARKS = (SPY, BTC, TLT)  # always fetched: the betas' references and the scenarios' factors
# (label, factor, shock): every covered position moves by its 60-day beta to the factor times the shock; each scenario
# also runs on the factor's own class only (``factor_class``).
SCENARIOS = (('SPY', SPY, -0.03), ('BTC', BTC, -0.10), ('TLT', TLT, -0.02))
# (name, date): a real day replayed on today's positions, each moved by its own close-to-close return that day (a coin by
# its UTC day). Unlike SCENARIOS it carries the day's actual cross-asset moves, not a beta to one factor.
REPLAYS = (('Covid crash', '2020-03-16'), ('CPI shock', '2022-09-13'), ('Yen carry unwind', '2024-08-05'),
           ('Tariff shock', '2025-04-04'))
REPLAY_NOTE = ("Each replay moves today's positions by the close-to-close return each symbol actually had that day (a coin "
               "its UTC day, from Alpaca's split-adjusted daily bars). pnl_usd is null while any position has no bar that "
               "day (it did not trade yet); covered_pnl_usd is the sum over the positions that did, with their share of "
               "the book's gross. History, not a forecast.")
SCOPE_NOTE = ('Paper Alpaca positions only. Demo legs are excluded: the OKX and Bybit demo perps (the crypto sleeves\' '
              'mirror and the Kalshi-bet hedge), the Kalshi demo bets and the retired Kalshi demo perps are demo money '
              '(book.demo_usd), not evidence.')
METHOD_NOTE = (f'Parametric, from the sample covariance of the last {WINDOW} daily close-to-close returns on the NYSE '
               'session grid (crypto measured between the same dates), ending on the last date every class has completed '
               '(a coin\'s UTC day ends 4 hours after the NYSE close; until then the latest session waits, never a coin '
               'price carried onto it). VaR 95% = 1.645 x 1-day vol, ES 97.5% = 2.338 x 1-day vol, zero mean; the worst '
               f'day is today\'s positions over the {WINDOW} returns. Betas are {WINDOW}-day betas; the book\'s over its '
               'equity, a sleeve\'s over its capital. Class risk is each class\'s contribution to the book\'s 1-day vol '
               '(the classes add up to it; a hedge is negative). Scenarios move every position (or only the factor\'s '
               'own class) by its beta to SPY, BTC or TLT. Shares are valued at the last session\'s official close '
               'outside NYSE hours once its bar has settled (20 minutes after the close; until then at the last trade, '
               'labelled extended hours), coins at their last trade. The overnight horizon uses the coins\' own calendar-day '
               'vol x sqrt(hours / 24).')
UNCOVERED = {'no_bars': 'no daily bars', 'short_history': f'fewer than {WINDOW + 1} closes on the grid',
             'no_market_value': 'no market value'}
WINDOW_RULE = 'ends on the last date every class has completed'


class Unavailable(RuntimeError):
    """``refresh`` cannot build a current view: no current account read, or no bars at all. The job fails; nothing
    older is served as current."""


class NoAccount(Unavailable):
    """``refresh`` found no current account read (``account_current``): the account job failed, or has not run. It is
    the account job's outage, not the risk view's own read, so the scheduler runs the risk job again on the first pass
    whose account read is current instead of at its next hourly cadence (terminal/scheduler.py ``risk_owed``)."""


def account_current(account) -> bool:
    """Whether ``account`` (the account job's value, ``lab.trading.live.status``) is a current read the view can be built on:
    a ``positions`` list and an ``account`` that did not fail. A failed read (``account: {status: 'failed', ...}``) is
    not, even when it holds positions read before the failing call."""
    if not isinstance(account, dict) or not isinstance(account.get('positions'), list):
        return False
    inner = account.get('account')
    return not (isinstance(inner, dict) and inner.get('status') == 'failed')


def held_qty(account) -> dict | None:
    """``{symbol: qty}`` of a current account read (``account_current``), None otherwise: what the scheduler compares
    to tell a fill (a session's or a stop's) from a re-mark. Marks and values move every minute; quantities only on a
    fill."""
    if not account_current(account):
        return None
    return {p['symbol']: p['qty'] for p in positions_of(account)}


def _f(v) -> float | None:
    return book._f(v)


def _round(v, nd: int = 2):
    return round(v, nd) if v is not None else None


def _sym(s) -> str:
    """A symbol as the Alpaca positions name it: ``SPY``, ``BTCUSD`` (a data symbol's ``/`` dropped)."""
    return book._sym(s).strip().upper()


def is_crypto(position: dict) -> bool:
    return position.get('asset_class') == 'crypto'


def data_symbol(symbol: str, crypto: bool) -> str:
    """The bars endpoint's symbol: ``BTC/USD`` for a coin, the ticker for a share."""
    return f'{book.coin_of_alpaca(symbol)}/USD' if crypto else symbol


def asset_class(position: dict) -> str:
    """The position's ``book.exposure`` class (``book.line_class``): Crypto for a coin or a coin ETF, else its share class."""
    sym = _sym(position.get('symbol'))
    return book.line_class(book.coin_of_alpaca(sym) if is_crypto(position) else book.asset_class(sym))


def factor_class(factor: str) -> str:
    """The asset class a scenario factor belongs to: US equity (SPY), Crypto (BTC), Rates (TLT)."""
    return asset_class({'symbol': factor, 'asset_class': 'crypto' if factor == BTC else 'us_equity'})


def _stamp(text) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo is not None else None


# ------------------------------------------------------------------ the NYSE calendar (lab.desk.regime's)

def nyse_day(d: date) -> bool:
    """Whether ``d`` is an NYSE session (lab.desk.regime's calendar: its last closed session at 23:59 New York is ``d``)."""
    from lab.desk.regime import last_closed_session
    return last_closed_session(datetime(d.year, d.month, d.day, 23, 59, tzinfo=NY)) == d.isoformat()


def regular_hours(now: datetime) -> bool:
    """NYSE regular hours: from 09:30 New York on a session day until its close (an early close included)."""
    from lab.desk.regime import last_closed_session
    local = now.astimezone(NY)
    return (nyse_day(local.date()) and (local.hour, local.minute) >= US_OPEN
            and last_closed_session(now) != local.date().isoformat())


def next_us_open(now: datetime) -> datetime | None:
    """The next NYSE open (09:30 New York) after ``now``."""
    local = now.astimezone(NY)
    for i in range(15):
        d = local.date() + timedelta(days=i)
        if nyse_day(d):
            opens = datetime(d.year, d.month, d.day, *US_OPEN, tzinfo=NY)
            if opens > now:
                return opens
    return None


# ------------------------------------------------------------------ inputs

def positions_of(account: dict | None) -> list[dict]:
    """The paper Alpaca positions (the account job's rows, or /api/desk's ``positions_index``): ``{symbol, asset_class,
    usd, qty, price, owners}``, ``usd`` the broker's signed market value and ``price`` its mark (None when unknown)."""
    out = []
    for p in (account or {}).get('positions') or []:
        if isinstance(p, dict) and p.get('symbol'):
            out.append({'symbol': _sym(p['symbol']), 'asset_class': p.get('asset_class'), 'usd': _f(p.get('market_value')),
                        'qty': _f(p.get('qty')), 'price': _f(p.get('current_price')),
                        'owners': list(p.get('owners') or []), 'market_value': p.get('market_value')})
    return out


def sleeves_of(account: dict | None) -> dict:
    """``{sleeve: {targets, unit, capital}}`` from the journal's sleeves (``notional`` or ``shares``) or the slim ones
    /api/desk serves as ``accounts.sleeves`` (``targets``)."""
    out = {}
    for name, s in ((account or {}).get('sleeves') or {}).items():
        if not isinstance(s, dict):
            continue
        usd = s.get('unit') == 'usd' or bool(s.get('notional')) or s.get('kind') == 'crypto'
        targets = s.get('targets') if 'targets' in s else (s.get('notional') if usd else s.get('shares'))
        out[name] = {'targets': targets or {}, 'unit': 'usd' if usd else 'shares', 'capital': _f(s.get('capital'))}
    return out


def equity_of(account: dict | None) -> float | None:
    a = account or {}
    inner = a.get('account') if isinstance(a.get('account'), dict) else {}
    return _f(inner.get('equity')) if inner else _f(a.get('equity'))


def _day(row: dict) -> str | None:
    d = str(row.get('d') or row.get('t') or '')[:10]
    return d if len(d) == 10 else None


def _rows(bars: dict) -> dict[str, list[dict]]:
    """``{symbol: [{d, o, h, l, c}]}`` sorted by date, one bar a date, keyed as the positions name symbols. Takes this
    module's rows or Alpaca's (``t``)."""
    out = {}
    for sym, rows in (bars or {}).items():
        by_day = {}
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            d, c = _day(r), _f(r.get('c'))
            if d and c and c > 0:
                by_day[d] = {'d': d, 'o': _f(r.get('o')), 'h': _f(r.get('h')), 'l': _f(r.get('l')), 'c': c}
        out[_sym(sym)] = [by_day[d] for d in sorted(by_day)]
    return out


def coins_of(bars: dict | None, held: list[dict], orders: list[dict]) -> set[str]:
    """The symbols that are coins: a bars key the crypto endpoint names (``BTC/USD``), a held crypto position, a planned
    crypto order, and BTC."""
    return ({_sym(k) for k in (bars or {}) if '/' in str(k)} | {p['symbol'] for p in held if is_crypto(p)}
            | {o['symbol'] for o in orders if o['crypto']} | {BTC})


def class_through(rows: dict[str, list[dict]], coins: set[str]) -> dict[str, str]:
    """``{'stocks': date, 'crypto': date}``: the latest completed bar of each class the bars hold (a class without bars
    is absent)."""
    out: dict[str, str] = {}
    for sym, rs in rows.items():
        if rs:
            cls = 'crypto' if sym in coins else 'stocks'
            out[cls] = max(out.get(cls, ''), rs[-1]['d'])
    return out


# ------------------------------------------------------------------ the statistics

def grid(rows: dict[str, list[dict]], end: str | None = None) -> tuple[list[str], str]:
    """The ``WINDOW`` + 1 dates the returns are measured on, none after ``end``, and the grid's kind: SPY's last dates
    ('nyse'), else every date any symbol has ('calendar'). Fewer dates: an empty grid."""
    dates, kind = _grid_dates(rows)
    dates = [d for d in dates if end is None or d <= end]
    return (dates[-(WINDOW + 1):], kind) if len(dates) > WINDOW else ([], kind)


def _grid_dates(rows: dict[str, list[dict]]) -> tuple[list[str], str]:
    ref = [r['d'] for r in rows.get(SPY) or []]
    kind = 'nyse' if len(ref) > WINDOW else 'calendar'
    return (ref if kind == 'nyse' else sorted({r['d'] for rs in rows.values() for r in rs})), kind


def returns_on(rows: list[dict], dates: list[str]) -> list[float] | None:
    """Close-to-close returns between consecutive grid dates, each date's price the last close at or before it (at most
    ``MAX_GAP`` days earlier). None when a date has no price."""
    if not dates or not rows:
        return None
    days = [r['d'] for r in rows]
    prices, i = [], 0
    for g in dates:
        while i < len(days) and days[i] <= g:
            i += 1
        if not i:
            return None
        last = rows[i - 1]
        if (date.fromisoformat(g) - date.fromisoformat(last['d'])).days > MAX_GAP:
            return None
        prices.append(last['c'])
    return [b / a - 1 for a, b in zip(prices, prices[1:])]


def atr_pct(rows: list[dict], n: int = ATR_DAYS) -> float | None:
    """The ``n``-day average true range over the last close, a fraction (lab.desk.regime.atr_pct's rule)."""
    rows = [r for r in rows if r.get('h') is not None and r.get('l') is not None]
    if len(rows) < n + 1:
        return None
    trs = [max(r['h'] - r['l'], abs(r['h'] - p['c']), abs(r['l'] - p['c'])) for p, r in zip(rows[-n - 1:-1], rows[-n:])]
    return statistics.fmean(trs) / rows[-1]['c'] if rows[-1]['c'] else None


class Cov:
    """The sample covariance (n - 1) of the symbols' return series, computed once a pair."""

    def __init__(self, series: dict[str, list[float]]):
        self.series = series
        self.mean = {s: statistics.fmean(r) for s, r in series.items()}
        self._memo: dict = {}

    def __call__(self, a: str, b: str) -> float:
        key = (a, b) if a <= b else (b, a)
        if key not in self._memo:
            ra, rb, ma, mb = self.series[a], self.series[b], self.mean[a], self.mean[b]
            self._memo[key] = sum((x - ma) * (y - mb) for x, y in zip(ra, rb)) / (len(ra) - 1)
        return self._memo[key]

    def beta(self, s: str, ref: str) -> float | None:
        if s not in self.series or ref not in self.series:
            return None
        var = self(ref, ref)
        return self(s, ref) / var if var > 0 else None

    def variance(self, u: dict[str, float]) -> float:
        return sum(u[a] * u[b] * self(a, b) for a in u for b in u)


def _vol(cov: Cov, u: dict[str, float] | None) -> float | None:
    return math.sqrt(max(cov.variance(u), 0.0)) if u is not None else None


def _covered(u: dict[str, float | None], series: dict) -> dict[str, float] | None:
    """``u`` when every symbol in it has a known value and a return series, else None (a partial book is not the book)."""
    return u if all(x is not None and s in series for s, x in u.items()) else None


def _dollar_beta(cov: Cov, u: dict[str, float] | None, ref: str) -> float | None:
    if u is None or ref not in cov.series:
        return None
    betas = [cov.beta(s, ref) for s in u]
    return sum(x * b for x, b in zip(u.values(), betas)) if all(b is not None for b in betas) else None


def _over(x, base):
    return x / base if x is not None and base else None


def scenario(rows: list[dict], factor: str, shock: float, own_class: str | None = None) -> tuple[float | None, list[dict]]:
    """``(pnl_usd, by_class)`` of moving each position row (``{asset_class, usd, beta_spy|beta_btc|beta_tlt}``) by its
    beta to ``factor`` times ``shock``: every row, or only the rows of ``own_class``. ``by_class`` is
    ``[{asset_class, pnl_usd}]``, largest first; a class with a row of unknown value or beta is None, and so is the total.
    The total is the sum of the rounded parts, so the parts add up to it to the cent."""
    key = {SPY: 'beta_spy', BTC: 'beta_btc', TLT: 'beta_tlt'}[factor]
    parts: dict[str, float | None] = {}
    for r in rows:
        cls = r.get('asset_class')
        if own_class is not None and cls != own_class:
            continue
        usd, beta = _f(r.get('usd')), _f(r.get(key))
        before = parts.get(cls, 0.0)
        parts[cls] = None if before is None or usd is None or beta is None else before + usd * beta * shock
    by_class = [{'asset_class': cls, 'pnl_usd': _round(x)} for cls, x in parts.items()]
    by_class.sort(key=lambda c: (c['pnl_usd'] is None, -abs(c['pnl_usd'] or 0), c['asset_class']))
    known = [c['pnl_usd'] for c in by_class]
    total = round(sum(known), 2) if None not in known else None
    return total, by_class


def replay(rows: list[dict], returns: dict) -> dict:
    """One ``REPLAYS`` day on today's position rows (``{symbol, asset_class, usd}``): ``returns`` is ``{symbol: r}`` for
    that day, a symbol absent or None when it had no bar. ``by_class`` splits the covered P&L; ``pnl_usd`` is the total
    only when every position is covered (a partial sum is not the total), ``covered_pnl_usd`` and ``covered_share`` (of
    gross) say what the covered part is."""
    parts: dict[str, float] = {}
    uncovered, gross, covered_gross = [], 0.0, 0.0
    for r in rows:
        usd, ret = _f(r.get('usd')), _f(returns.get(r.get('symbol')))
        gross += abs(usd or 0.0)
        if usd is None or ret is None:
            uncovered.append(r.get('symbol'))
            continue
        covered_gross += abs(usd)
        parts[r.get('asset_class')] = parts.get(r.get('asset_class'), 0.0) + usd * ret
    by_class = sorted(({'asset_class': c, 'pnl_usd': _round(x)} for c, x in parts.items()),
                      key=lambda c: (-abs(c['pnl_usd']), c['asset_class']))
    covered = round(sum(c['pnl_usd'] for c in by_class), 2) if by_class else None
    return {'pnl_usd': covered if not uncovered else None, 'covered_pnl_usd': covered,
            'covered_share': _round(covered_gross / gross, 4) if gross else None, 'by_class': by_class,
            'uncovered': sorted(s for s in uncovered if s)}


def day_returns(rows: list[dict], day: str) -> float | None:
    """The close-to-close return on ``day`` from a symbol's daily bars: that day's close over the last close before it
    (within ``MAX_GAP`` days: a holiday, never a missing month), else None."""
    by = {_day(r): _f(r.get('c')) for r in rows or [] if isinstance(r, dict)}
    cur = by.get(day)
    prior = [d for d in by if d and d < day and by[d]]
    if not cur or not prior:
        return None
    prev = max(prior)
    if (date.fromisoformat(day) - date.fromisoformat(prev)).days > MAX_GAP:
        return None
    return cur / by[prev] - 1


def replay_returns(symbols: list[tuple[str, bool]], headers: dict | None, fetch=None, cache: dict | None = None) -> tuple[dict, list]:
    """``{day: {symbol: r | None}}`` for every ``REPLAYS`` day and ``symbols`` (``(symbol, crypto)``), and the read errors.
    History does not change, so ``cache`` (the scheduler's dict) keeps every answered symbol for good and a later run
    reads only symbols new to the book: one stocks and one coins request per day at most, none once all are known. A
    failed read caches nothing for its class and day (tried again next run)."""
    fetch = fetch or _get
    cache = {} if cache is None else cache
    errors = []
    for _, day in REPLAYS:
        known = cache.setdefault(day, {})
        d = date.fromisoformat(day)
        window = {'timeframe': '1Day', 'start': f'{d - timedelta(days=MAX_GAP + 3)}T00:00:00Z',
                  'end': f'{d + timedelta(days=1)}T00:00:00Z', 'limit': 10000}
        for crypto in (False, True):
            todo = sorted({s for s, c in symbols if c is crypto and s not in known})
            if not todo:
                continue
            names = {data_symbol(s, True) if crypto else s: s for s in todo}
            url = f'{ALPACA_DATA}/v1beta3/crypto/us/bars' if crypto else f'{ALPACA_DATA}/v2/stocks/bars'
            query = {'symbols': ','.join(names), **window, **({} if crypto else {'adjustment': 'all', 'feed': 'sip'})}
            try:
                got = {_sym(k): v for k, v in _pages(url, query, headers, fetch).items()}
            except Exception as e:  # noqa: BLE001 - this class's replay stays unknown until the next run
                errors.append(f"{day} {'crypto' if crypto else 'stocks'}: {book.clean_error(e)}")
                continue
            for name, s in names.items():
                known[s] = day_returns(got.get(_sym(name)) or [], day)
    return {day: dict(cache.get(day) or {}) for _, day in REPLAYS}, errors


# ------------------------------------------------------------------ the plan (the preview job's value)

def plan_orders(plan: dict | None, now: datetime) -> tuple[list[dict], dict]:
    """The served plan's orders still ahead of ``now`` (``[{symbol, crypto, side, qty, notional}]``) and the sessions
    they belong to (``{us, crypto}``: the plan's ``session_at``, or None when that session is not ahead). Only a preview
    (``status`` 'preview'); a session that has begun has traded or lapsed, so its orders are never applied twice. A crypto
    block without a plan (``regime.usable_session``) is no session: its 'no orders' is unknown, not zero (#3049)."""
    from lab.desk.regime import usable_session
    sessions = {'us': None, 'crypto': None}
    if not isinstance(plan, dict) or plan.get('status') != 'preview':
        return [], sessions
    out = []
    blocks = (('us', plan, False), ('crypto', plan.get('crypto') if usable_session(plan.get('crypto')) else {}, True))
    for name, block, crypto in blocks:
        at = _stamp(block.get('session_at'))
        if at is None or at <= now:
            continue
        sessions[name] = block.get('session_at')
        for o in block.get('orders') or []:
            if isinstance(o, dict) and o.get('symbol'):
                out.append({'symbol': _sym(o['symbol']), 'crypto': crypto or '/' in str(o['symbol']),
                            'side': o.get('side'), 'qty': _f(o.get('qty')), 'notional': _f(o.get('notional')), 'session': name})
    return out, sessions


def _plan_close(plan: dict, symbol: str) -> float | None:
    """The plan's own close of ``symbol`` (any sleeve's ``explain.<symbol>.close``), only when positive."""
    for block in (plan, plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}):
        for s in (block.get('sleeves') or {}).values():
            explain = s.get('explain') if isinstance(s, dict) else None
            for sym, ex in (explain or {}).items():
                c = _f(ex.get('close')) if isinstance(ex, dict) else None
                if _sym(sym) == symbol and c is not None and c > 0:
                    return c
    return None


# ------------------------------------------------------------------ the view

def _value(p: dict, rows: dict, rth: bool, closed: str) -> dict:
    """The position valued (module docstring): ``usd``, ``mark``, ``mark_basis``, ``mark_session``. Outside regular hours
    a share without the last closed session's bar (until it has settled, 20 minutes after the close:
    ``sessions_through``) keeps the broker's last trade, labelled 'extended_hours_last': it may be an extended-hours
    print."""
    usd, qty, price = p['usd'], p['qty'], p['price']
    mark = price if price is not None and price > 0 else (usd / qty if usd is not None and qty else None)
    if is_crypto(p):
        return {'usd': usd, 'mark': mark, 'mark_basis': 'crypto_last', 'mark_session': None}
    if rth:
        return {'usd': usd, 'mark': mark, 'mark_basis': 'last_trade', 'mark_session': None}
    last = (rows.get(p['symbol']) or [None])[-1]
    if last is not None and last['d'] == closed and qty is not None:
        return {'usd': qty * last['c'], 'mark': last['c'], 'mark_basis': 'session_close', 'mark_session': last['d']}
    return {'usd': usd, 'mark': mark, 'mark_basis': 'extended_hours_last', 'mark_session': None}


def build(account: dict | None, bars: dict | None, now: datetime, plan: dict | None = None) -> dict:
    """The risk view (module docstring) of ``account`` (the account job's value) from ``bars`` (``{symbol: [{d|t, o, h, l,
    c}]}``, a symbol as the positions name it or as the bars endpoint does) and ``plan`` (the preview job's value, for
    ``post_plan``). Pure: reads no network, file or job."""
    from lab.desk.regime import last_closed_session
    rows = _rows(bars)
    held = positions_of(account)
    orders, sessions = plan_orders(plan, now)
    coins = coins_of(bars, held, orders)
    through = class_through(rows, coins)
    end = min(through.values()) if through else None
    dates, kind = grid(rows, end)
    series = {}
    for sym, rs in rows.items():
        r = returns_on(rs, dates)
        if r is not None:
            series[sym] = r
    cov = Cov(series)
    equity = equity_of(account)
    rth, closed = regular_hours(now), last_closed_session(now)
    for p in held:
        p.update(_value(p, rows, rth, closed))
    positions, exact, uncovered, u = [], [], [], {}
    for p in held:
        sym, usd = p['symbol'], p['usd']
        reason = ('no_market_value' if usd is None else None) or (None if sym in series else
                                                                  'short_history' if rows.get(sym) else 'no_bars')
        if reason:
            uncovered.append({'symbol': sym, 'usd': _round(usd), 'reason': reason})
        else:
            u[sym] = u.get(sym, 0.0) + usd
        vol = math.sqrt(cov(sym, sym)) if sym in series else None
        betas = {f'beta_{k}': cov.beta(sym, ref) for k, ref in (('spy', SPY), ('btc', BTC), ('tlt', TLT))}
        known = [abs(b) for b in betas.values() if b is not None]
        exact.append({'symbol': sym, 'asset_class': asset_class(p), 'usd': usd, **betas})
        positions.append({'symbol': sym, 'asset_class': asset_class(p), 'usd': _round(usd), 'mark': _round(p['mark'], 10),
                          'mark_basis': p['mark_basis'], 'mark_session': p['mark_session'], 'vol_1d': _round(vol, 6),
                          'vol_60d': _round(vol * math.sqrt(252 if kind == 'nyse' else 365), 4) if vol is not None else None,
                          'atr_pct': _round(atr_pct(rows.get(sym) or []), 6),
                          'risk_1d_usd': _round(abs(usd) * vol) if vol is not None and usd is not None else None,
                          **{k: _round(b, 4) for k, b in betas.items()},
                          'beta_unstable': any(b > BETA_UNSTABLE for b in known) if known else None})
    missing = {x['symbol'] for x in uncovered}
    whole = u if not missing else None  # the book's dollar vector, None when a position is not covered
    vol = _vol(cov, whole)

    # classes: each class's Euler contribution to the book's 1-day vol
    by_class: dict[str, list[dict]] = {}
    for p, row in zip(held, positions):
        by_class.setdefault(row['asset_class'], []).append(p)
    classes = []
    for cls, members in by_class.items():
        gaps = sorted({p['symbol'] for p in members} & missing)
        usd = book._sum(p['usd'] for p in members)
        contrib = None
        if whole is not None and vol:
            contrib = sum(whole[a] * sum(cov(a, b) * whole[b] for b in whole) for a in {p['symbol'] for p in members}) / vol
        classes.append({'asset_class': cls, 'usd': _round(usd), 'gross_usd': _round(book._sum(abs(p['usd']) if p['usd'] is not None else None
                                                                                             for p in members)),
                        'risk_1d_usd': _round(contrib), 'share': _round(_over(contrib, vol), 4), 'uncovered': gaps})
    classes.sort(key=lambda c: (c['risk_1d_usd'] is None, -abs(c['risk_1d_usd'] or 0), -abs(c['usd'] or 0), c['asset_class']))

    # sleeves: each position split among its owners by their targets, as book.exposure's legs are (book.holdings)
    sleeves = sleeves_of(account)
    parts: dict[str, dict[str, float | None]] = {}
    for item in book.holdings([{**p, 'market_value': p['usd']} for p in held], sleeves, None, None, {}, None):
        name = item.get('alpha') or 'unattributed'
        parts.setdefault(name, {})
        sym = _sym(item.get('symbol'))
        before = parts[name].get(sym, 0.0)
        parts[name][sym] = None if before is None or item.get('usd') is None else before + item['usd']
    sleeve_rows = []
    for name, vec in parts.items():
        gaps = sorted(set(vec) & missing)
        own = None if gaps else {s: x for s, x in vec.items()}
        svol = _vol(cov, own)
        capital = (sleeves.get(name) or {}).get('capital')
        sleeve_rows.append({'sleeve': name, 'usd': _round(book._sum(vec.values())),
                            'gross_usd': _round(book._sum(abs(x) if x is not None else None for x in vec.values())),
                            'capital_usd': _round(capital), 'vol_1d_usd': _round(svol),
                            'var95_1d_usd': _round(Z95 * svol) if svol is not None else None,
                            'beta_spy': _round(_over(_dollar_beta(cov, own, SPY), capital), 4),
                            'beta_btc': _round(_over(_dollar_beta(cov, own, BTC), capital), 4), 'uncovered': gaps})
    sleeve_rows.sort(key=lambda s: (s['sleeve'] == 'unattributed', -abs(s['usd'] or 0), s['sleeve']))

    # the book: parametric VaR and ES, and today's positions over the window's days
    sizes = [abs(p['usd']) if p['usd'] is not None else None for p in held]
    known = None not in sizes
    ranked = sorted(held, key=lambda p: -abs(p['usd'])) if known else []
    beta_spy_usd, beta_btc_usd = _dollar_beta(cov, whole, SPY), _dollar_beta(cov, whole, BTC)
    top5 = _over(sum(abs(p['usd']) for p in ranked[:5]), equity) if known else None
    worst = worst_at = None
    if whole is not None and dates:
        pnl = [sum(x * series[s][t] for s, x in whole.items()) for t in range(len(dates) - 1)]
        t = min(range(len(pnl)), key=pnl.__getitem__)
        worst, worst_at = -pnl[t], dates[t + 1]
    book_row = {'equity_usd': _round(equity), 'usd': _round(book._sum(p['usd'] for p in held)),
                'gross_usd': _round(book._sum(sizes)), 'vol_1d_usd': _round(vol),
                'var95_1d_usd': _round(Z95 * vol) if vol is not None else None,
                'es97_5_1d_usd': _round(ES975 * vol) if vol is not None else None,
                'hist_worst_1d_usd': _round(worst), 'hist_worst_date': worst_at,
                'beta_spy': _round(_over(beta_spy_usd, equity), 4), 'beta_btc': _round(_over(beta_btc_usd, equity), 4),
                'beta_spy_usd': _round(beta_spy_usd), 'beta_btc_usd': _round(beta_btc_usd),
                'top5_pct_equity': _round(top5, 4), 'top5': [p['symbol'] for p in ranked[:5]]}

    scenarios = []
    for own in (False, True):
        for label, factor, shock in SCENARIOS:
            cls = factor_class(factor) if own else None
            pnl, split = scenario(exact, factor, shock, cls)
            gaps = sorted(s for s in missing if cls is None or asset_class(next(p for p in held if p['symbol'] == s)) == cls)
            scenarios.append({'name': f"{label} −{abs(shock):.0%} ({f'{cls} only, via' if own else 'all positions via'} "
                                      f'{WINDOW}-day beta)',
                              'factor': factor, 'shock': shock, 'transmission': 'beta_own_class' if own else 'beta',
                              'applies_to': cls or 'all', 'pnl_usd': pnl, 'by_class': split,
                              'uncovered': gaps + ([factor] if factor not in series else [])})

    post = _post_plan(plan, orders, sessions, held, rows, series, cov, coins)
    return {'as_of': now.astimezone(timezone.utc).isoformat(timespec='seconds'),
            'bars_through': dates[-1] if dates else None,
            'window': {'returns': WINDOW, 'first': dates[0] if dates else None, 'last': dates[-1] if dates else None, 'grid': kind,
                       'through': through, 'excluded': [d for d in _grid_dates(rows)[0] if end is not None and d > end],
                       'rule': WINDOW_RULE},
            'scope': SCOPE_NOTE, 'method': METHOD_NOTE,
            'coverage': {'positions': len(held), 'with_bars': len(held) - len(uncovered), 'uncovered': uncovered},
            'positions': sorted(positions, key=lambda r: (r['usd'] is None, -abs(r['usd'] or 0), r['symbol'])),
            'classes': classes, 'sleeves': sleeve_rows, 'book': book_row, 'scenarios': scenarios,
            'horizons': _horizons(now, rows, through, coins, held, post, sessions),
            'post_plan': post['view'] if post else None}


def _post_plan(plan, orders, sessions, held, rows, series, cov, coins) -> dict | None:
    """The book after the plan's orders still ahead (module docstring): ``{view, crypto}``, ``crypto`` the post-plan
    coins' dollar vector (None when one is unknown) for the overnight horizon. None without a preview."""
    if not isinstance(plan, dict) or plan.get('status') != 'preview':
        return None
    post: dict[str, float | None] = {}
    crypto: dict[str, bool] = {}
    marks: dict[str, float | None] = {}
    for p in held:
        before = post.get(p['symbol'], 0.0)
        post[p['symbol']] = None if before is None or p['usd'] is None else before + p['usd']
        crypto[p['symbol']] = is_crypto(p)
        marks[p['symbol']] = p['mark']
    unpriced, applied = [], {'us': 0, 'crypto': 0}
    for o in orders:
        sym, sign = o['symbol'], {'buy': 1.0, 'sell': -1.0}.get(str(o['side']).lower())
        price = marks.get(sym) if sym in marks else ((rows.get(sym) or [{}])[-1].get('c') or _plan_close(plan, sym))
        if sign is not None and o['qty'] is not None and o['qty'] > 0 and price is not None and price > 0:
            delta = sign * o['qty'] * price
        elif sign is not None and o['qty'] is None and o['notional'] is not None and o['notional'] > 0:
            delta = sign * o['notional']
        else:
            unpriced.append(sym)
            continue
        before = post.get(sym, 0.0)
        post[sym] = None if before is None else before + delta
        crypto.setdefault(sym, o['crypto'])
        applied[o['session']] += 1
    post = {s: x for s, x in post.items() if x is None or abs(x) >= 0.01}  # a position the plan closes is gone
    unpriced = sorted(set(unpriced))
    from lab.desk.regime import crypto_unavailable
    down = crypto_unavailable(plan)  # the crypto session's orders are unknown: a partial book is not the total (#3049)
    whole = _covered(post, series) if not unpriced and not down else None
    pvol = _vol(cov, whole)
    coins_after = {s: x for s, x in post.items() if crypto.get(s, s in coins)}
    total = lambda xs: _round(book._sum(xs)) if not unpriced and not down else None  # noqa: E731
    view = {'plan_at': plan.get('computed_at'), 'sessions': sessions, 'orders': applied,
            'usd': total(post.values()), 'gross_usd': total(abs(x) if x is not None else None for x in post.values()),
            'crypto_usd': total(coins_after.values()), 'vol_1d_usd': _round(pvol),
            'var95_1d_usd': _round(Z95 * pvol) if pvol is not None else None,
            'uncovered': sorted(s for s in post if s not in series), 'unpriced': unpriced, 'crypto_unavailable': down}
    known = not unpriced and not down and None not in coins_after.values()
    return {'view': view, 'crypto': coins_after if known else None, 'crypto_unavailable': down}


def _horizons(now, rows, through, coins, held, post, sessions) -> dict:
    """``horizons`` (module docstring): the coins' calendar-day vol and the crypto VaR to the next NYSE open."""
    end = through.get('crypto')
    days = sorted({r['d'] for s, rs in rows.items() if s in coins for r in rs if end and r['d'] <= end})
    dates = days[-(WINDOW + 1):] if len(days) > WINDOW else []
    series = {s: r for s, rs in rows.items() if s in coins and (r := returns_on(rs, dates)) is not None}
    cov = Cov(series)
    now_coins: dict[str, float | None] = {}
    for p in held:
        if is_crypto(p):
            before = now_coins.get(p['symbol'], 0.0)
            now_coins[p['symbol']] = None if before is None or p['usd'] is None else before + p['usd']
    vol_now = _vol(cov, _covered(now_coins, series))
    vol_post = _vol(cov, _covered(post['crypto'], series)) if post and post['crypto'] is not None else None
    opens = next_us_open(now)
    hours = (opens - now).total_seconds() / 3600 if opens else None
    var_now = Z95 * vol_now * math.sqrt(hours / 24) if vol_now is not None and hours is not None else None
    var_post, session_at = None, None
    if post and hours is not None and not post['crypto_unavailable']:
        session = _stamp(sessions.get('crypto'))
        if session is not None and session < opens:
            session_at = sessions['crypto']
            before = (session - now).total_seconds() / 3600
            if vol_now is not None and vol_post is not None:
                var_post = Z95 * math.sqrt((vol_now ** 2 * before + vol_post ** 2 * (hours - before)) / 24)
        else:
            var_post = var_now  # no crypto session before the open: the plan changes no coin until then
    return {'crypto_vol_1d_usd': _round(vol_now), 'crypto_vol_1d_post_plan_usd': _round(vol_post),
            'crypto_grid': {'returns': WINDOW, 'first': dates[0] if dates else None,
                                                                   'last': dates[-1] if dates else None, 'grid': 'calendar'},
            'to_us_open': {'at': opens.astimezone(timezone.utc).isoformat(timespec='seconds') if opens else None,
                           'hours': _round(hours), 'crypto_var95_usd': _round(var_now),
                           'crypto_var95_post_plan_usd': _round(var_post), 'crypto_session_at': session_at}}


# ------------------------------------------------------------------ the bars (the risk job's read)

def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _get(url: str, headers: dict | None) -> dict:
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'research-desk/risk', **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.load(r)


def _pages(url: str, query: dict, headers: dict | None, fetch) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    token = None
    for _ in range(PAGES):
        body = fetch(f'{url}?{urllib.parse.urlencode({**query, **({"page_token": token} if token else {})}, safe="/,")}', headers)
        for sym, rows in ((body or {}).get('bars') or {}).items():
            out.setdefault(sym, []).extend(rows or [])
        token = (body or {}).get('next_page_token')
        if not token:
            break
    return out


def completed(rows: list[dict], through: str) -> list[dict]:
    """The bars dated at or before ``through``: a session or UTC day still in progress is not a daily return yet."""
    return [r for r in rows if (_day(r) or '9') <= through]


def sessions_through(now: datetime) -> dict[str, str]:
    """The completed session each class's read reaches at ``now`` (``fetch_bars``): the last NYSE session whose daily
    bar has settled, as the market read counts it (``lab.desk.regime.bars_through``: its close ``BAR_SETTLE['nyse']``, 20
    minutes, behind; review of #749: at ``SIP_DELAY`` the request ended seconds after the close), and the last UTC day
    ended ``SIP_DELAY`` ago."""
    from lab.desk.regime import bars_through
    end = now - SIP_DELAY
    return {'stocks': bars_through(now), 'crypto': (end.astimezone(timezone.utc).date() - timedelta(days=1)).isoformat()}


def fetch_bars(symbols: list[tuple[str, bool]], now: datetime, headers: dict | None, fetch=None) -> tuple[dict, dict]:
    """Daily bars of ``symbols`` (``(symbol, crypto)``, as the positions name them) for the last ``LOOKBACK_DAYS``,
    batched per asset class: one request for the stocks and ETFs, SIP history (``adjustment=all``, as the signals read
    it) ending ``SIP_DELAY`` back, falling back to IEX when SIP is refused; one for the coins (Alpaca crypto bars).
    Completed bars only (``sessions_through``): a stock's through the last NYSE session whose bar has settled, a
    coin's through the last UTC day ended. Returns ``(bars, sources)``: a share keyed as the positions name it
    (``SPY``), a coin by its data symbol (``BTC/USD``), so the bars themselves say which symbols are coins
    (``coins_of``), a coin no longer held in a reused read included; a class whose read failed has no bars and its error
    in ``sources``."""
    fetch = fetch or _get
    start = _iso(now - timedelta(days=LOOKBACK_DAYS))
    end = now - SIP_DELAY
    through = sessions_through(now)
    stocks = sorted({s for s, c in symbols if not c})
    coins = sorted({s for s, c in symbols if c})
    bars, sources = {}, {}
    if stocks:
        source = {'symbols': len(stocks), 'through': through['stocks']}
        for feed in ('sip', 'iex'):
            query = {'symbols': ','.join(stocks), 'timeframe': '1Day', 'start': start, 'adjustment': 'all', 'feed': feed,
                     'limit': 10000, **({'end': _iso(end)} if feed == 'sip' else {})}
            try:
                got = _pages(f'{ALPACA_DATA}/v2/stocks/bars', query, headers, fetch)
            except Exception as e:  # noqa: BLE001 - SIP refused or down: IEX next; both failed: the stocks read uncovered
                source[f'{feed}_error'] = book.clean_error(e)
                continue
            bars.update({_sym(s): completed(rows, through['stocks']) for s, rows in got.items()})
            source |= {'feed': feed, 'end': query.get('end')}
            break
        else:
            source |= {'feed': None, 'error': source.get('iex_error')}
        sources['stocks'] = source
    if coins:
        source = {'symbols': len(coins), 'through': through['crypto'], 'feed': 'crypto'}
        query = {'symbols': ','.join(data_symbol(s, True) for s in coins), 'timeframe': '1Day', 'start': start, 'limit': 10000}
        try:
            got = _pages(f'{ALPACA_DATA}/v1beta3/crypto/us/bars', query, headers, fetch)
            bars.update({data_symbol(_sym(s), True): completed(rows, through['crypto']) for s, rows in got.items()})
        except Exception as e:  # noqa: BLE001 - the coins read uncovered
            source = {**source, 'feed': None, 'error': book.clean_error(e)}
        sources['crypto'] = source
    return bars, sources


def reusable(cache: dict | None, symbols, now: datetime) -> bool:
    """Whether ``cache`` (the last read ``refresh`` kept) can stand for a read at ``now``: it reached the same completed
    sessions (``sessions_through``: the same UTC day for the coins, the same closed NYSE session for the shares), it
    holds every symbol needed, and no class failed in it."""
    if not isinstance(cache, dict) or not cache.get('bars'):
        return False
    return (cache.get('through') == sessions_through(now) and set(symbols) <= set(cache.get('symbols') or ())
            and not any(v.get('error') for v in (cache.get('sources') or {}).values()))


def refresh(account: dict | None, now: datetime | None = None, headers: dict | None = None, fetch=None,
            plan: dict | None = None, cache: dict | None = None, reuse: bool = False, replays: dict | None = None) -> dict:
    """The ``risk`` job's run: the bars of every held symbol, every symbol the plan orders and the benchmarks
    (``fetch_bars``), then ``build``, with ``sources``. ``cache`` (the scheduler's dict) keeps the last whole read; with
    ``reuse`` (a run owed to a fill) a read that is still ``reusable`` stands in for a new one (``sources.*.read_at`` says
    when it was read). ``NoAccount`` (an ``Unavailable``) without a current account read (the account job failed, or has
    not run; no bars are read then), ``Unavailable`` when no bars could be read at all."""
    now = now or datetime.now(timezone.utc)
    if not account_current(account):
        raise NoAccount('no current Alpaca account read: the risk view needs this hour\'s positions')
    held = {(p['symbol'], is_crypto(p)) for p in positions_of(account)}
    held |= {(SPY, False), (TLT, False), (BTC, True)}
    held |= {(o['symbol'], o['crypto']) for o in plan_orders(plan, now)[0]}
    if reuse and reusable(cache, held, now):
        bars, sources = cache['bars'], cache['sources']
    else:
        if headers is None:
            from lab.trading import safety
            headers = safety.market_data_headers()
            if not headers:
                raise Unavailable('Alpaca market data keys are not set in this environment')
        bars, sources = fetch_bars(sorted(held), now, headers, fetch)
        sources = {k: {**v, 'read_at': _iso(now)} for k, v in sources.items()}
        if cache is not None:
            cache.clear()
            cache.update(bars=bars, sources=sources, symbols=sorted(held), through=sessions_through(now))
    if not bars:
        raise Unavailable('no daily bars: ' + '; '.join(f"{k}: {v.get('error') or 'empty'}" for k, v in sources.items()))
    view = build(account, bars, now, plan=plan)
    last = (view.get('window') or {}).get('last')
    if replays is not None:  # the scheduler's run (``replays`` is its permanent cache); a test or a caller without one: none
        try:  # display only: a replay that cannot be read never costs the risk view
            if headers is None:  # a reused bar read fetched no keys
                from lab.trading import safety
                headers = safety.market_data_headers()
            held_now = sorted({(p['symbol'], is_crypto(p)) for p in positions_of(account)})
            rets, errors = replay_returns(held_now, headers, fetch, replays)
            rows = [{'symbol': p.get('symbol'), 'asset_class': p.get('asset_class'), 'usd': p.get('usd')}
                    for p in view.get('positions') or []]
            view['replays'] = [{'name': name, 'date': day, **replay(rows, rets[day])} for name, day in REPLAYS]
            view['replay_method'] = REPLAY_NOTE
        except Exception as e:  # noqa: BLE001 - named in the view, retried next run
            errors = [f'replays: {book.clean_error(e)}']
        if errors:
            view['replay_errors'] = errors
    return {**view, 'sources': {k: {**v, 'window_last': last} for k, v in sources.items()}}

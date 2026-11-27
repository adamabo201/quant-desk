"""Read-only views behind the v2 trader room's Book page (docs/product/ui-spec.md, "v2: trader room" -> "New payload fields").
Nothing here places, sizes or cancels an order.

``accounts.okx_demo``, ``accounts.binance_testnet``, ``accounts.bybit_demo`` in /api/desk
    ``{env, at, equity, day_pl, open_pl, baseline_pl, error, keys, positions: [{symbol, side, qty, avg, mark, value, pnl,
    alpha}]}``, one per demo/testnet account.
    * The venue the hedge job trades (``PERPS_VENUE``, OKX by default) is not read again: its account is the hedge job's
      own read every minute (``lab.trading.perps.cycle``, ``accounts.perps``). The other accounts are read by the service's
      ``venue_accounts`` job (every minute, in parallel; each ccxt call bounded by ``READ_TIMEOUT_MS`` and the whole read
      by ``DEADLINE``). A request never reads a venue.
    * ``equity``: the USDT (margin currency) equity. OKX's play-money total across coins is never shown.
    * A venue without an order path (``REFERENCE_ONLY``: the Binance spot testnet, docs/architecture/venues.md "none: no order
      path") is served reference-only: ``status: 'reference_only'``, ``positions: []``, ``baseline_pl``, ``day_pl``,
      ``equity`` and ``open_pl`` null, and ``seed_drift: {usd, coins, note}``. Nothing we did moved its balances (no
      job can order there), so their change since the registered baseline (``CcxtVenue.equity_vs_baseline``; ``coins``:
      how many coins moved by at least $10) is the venue's seed drifting, not positions or P&L. The ``venue_accounts``
      job still reads it and records that change in the equity history; a failed read keeps the failure shape below.
    * ``day_pl``: the change since the UTC day began (00:00 UTC, crypto's daily close): the value now minus the last
      recorded value at or before midnight, when that point is at most ``BASE_MAX_AGE`` older than midnight; else null.
    * ``open_pl``: the sum of the positions' unrealised P&L; null where the venue reports none (spot balances).
    * A failed read follows the Kalshi rule: ``{env, keys, error, failed_at, last_ok_at}`` and no figures (``failed_at``:
      when it failed; no ``at``). A venue without keys: ``keys: false``, ``error: 'no keys'`` and every figure null.

``/api/equity?venue=okx|kalshi|binance|bybit`` (``equity_view``)
    ``period`` 1M, 3M and ALL (#2982) serve the daily bars (``daily``: the last read at or before each UTC midnight, kept for
    good in ``HISTORY_DIR/daily``) and the latest read, from the first recorded day (``first_at``): never back-filled or
    interpolated, a day without a read is a gap. ``markers``: daily changes of at least ``STEP_PCT`` (``kind: 'step'``,
    ``amount``), which ``change`` leaves out; ``basis`` says what the points are. ``venue=total`` (``total_view``) adds the
    accounts on the days each has a read.
    The values this module records (``record_history``, at most one point per ``HISTORY_STEP``, ``HISTORY_DAYS`` kept on
    the data volume) in the Alpaca endpoint's shape ``{period, timeframe, points: [[unix s, value]], base_value, at}``,
    plus ``venue`` and ``series``: OKX and Bybit ``equity`` (USDT), Kalshi ``equity`` (the demo account's value: cash plus
    the positions at the production mid, ``equity_usd``, as the header shows it; only reads the demo API confirmed are
    recorded), Binance ``baseline_pl``. ``base_value`` is the UTC day's base, so the chart's change equals
    ``day_pl``. A ``REFERENCE_ONLY`` venue's view adds ``status: 'reference_only'`` and ``note`` (``SEED_DRIFT_NOTE``):
    its curve is the seed drift that ``seed_drift.usd`` shows, not P&L.

``book.exposure[]`` in /api/desk (``exposure``)
    ``{underlying, asset_class, net_usd, paper_usd, demo_usd, legs: [{venue, alpha, instrument, usd, symbol}]}``: one row per
    coin held anywhere (a coin ETF's shares are in their coin's row, ``CRYPTO_ETF``), one per asset class of the other
    Alpaca shares (``asset_class``: ``ASSET_CLASSES``; a symbol not in ``ASSET_CLASS`` is ``US equity``) and ``Events``
    (Kalshi bets that are not crypto). A reference-only venue adds no leg (``REFERENCE_ONLY``), and its failed read is
    not in ``book.missing``, since no net depends on it. ``instrument`` is always one of ``INSTRUMENTS``: ``spot``
    (Alpaca crypto), ``shares`` (Alpaca equities), ``perp`` (the demo perps venues; on venue ``kalshi``,
    what is left on the retired Kalshi demo perps) or ``bets`` (Kalshi contracts), so the UI can group legs by venue and
    instrument. Kalshi crypto bets count at the hedge job's model delta (``hedge.coins[].bet_coins``) times the coin's
    price, so a hedge nets out here. A position two sleeves share is split between them pro rata by their targets (the
    perps mirror carries each crypto sleeve at its weight, so its perp leg is split the same way); a perp that both
    hedges Kalshi bets and mirrors the sleeves is split between the sleeves and the hedge (``perp_owners``). ``net_usd``
    is null when any leg's value is unknown.
    * Paper and demo money are never netted (AGENTS.md): each line adds ``paper_usd`` (its legs on a paper account,
      ``PAPER_VENUES``: Alpaca) and ``demo_usd`` (every other leg: the OKX and Bybit demo perps, the Kalshi demo bets and
      what is left on the retired Kalshi demo perps), each the sum of those rounded legs, null when one is unknown or
      when a venue in ``book.missing`` or ``book.pending`` can feed it (``FEEDS``, ``unread``: its legs are absent), and
      0 when there is none.
      ``net_usd`` is unchanged for compatibility, the listed legs' sum, and equals theirs when both are known.
      ``asset_class`` is the line's class: ``Crypto`` (``CRYPTO_CLASS``) for a coin's line, else the line itself (an
      ``ASSET_CLASSES`` line or ``Events``).
    * ``legs[].symbol`` (critique round 3, rank 10): the instrument a leg holds, so the UI can match a position to its
      legs. A paper leg is one position's part (Alpaca's symbol: ``VNQ``, ``BTCUSD``), so two ETFs a sleeve holds in one
      class are two legs (etf-tsmom-ls's SPY and IWM in US equity), and a position two sleeves share is one leg per
      sleeve (REIT: etf-sma-trend's VNQ and etf-tsmom-ls's VNQ). A demo leg keeps its one row per venue, alpha and
      instrument and names its symbol when it holds exactly one (the OKX perp ``BTC-USDT-SWAP``), else null (Events
      bets on several tickers, Kalshi crypto bets counted at the hedge's delta over several tickers, what is left on
      the retired Kalshi demo perps). Additive: a leg's other fields and every line's figures are unchanged.

``book.classes[]`` in /api/desk (``classes``)
    ``{asset_class, paper_usd, demo_usd, gross_usd, lines_n, children}``: ``book.exposure`` rolled up per ``asset_class``
    (``lines_n`` lines), largest ``|paper_usd|`` first, so crypto is one number. ``paper_usd`` and ``demo_usd`` are summed
    from the unrounded legs (a class equals its positions' total to the cent; null when one is unknown); ``gross_usd`` is
    the class's paper positions' absolute values summed (a long and a short both add, a position two sleeves share counts
    once; null when one is unknown). ``children`` is empty for a class that is one line (a share class, ``Events``);
    Crypto's are ``{underlying, paper_usd, demo_usd, lines_n, underlyings}`` for BTC and ETH (``CRYPTO_MAJORS``), then
    one ``Alts`` child (``ALTS``) for two or more other coins (a single other coin keeps its own child). A child can
    differ from its exposure line by a cent of rounding. A side a venue in ``book.missing`` or ``book.pending`` can feed
    is null on the class and its children (and ``gross_usd`` with the paper side). Volatility and risk share are not
    computed here: lab/desk/risk.py serves them (the ``risk`` display job).

``book.demo_usd`` in /api/desk (``book_view``)
    Every demo leg summed from the unrounded legs: the book's one demo figure. Null when one is unknown or any demo venue
    is in ``book.missing`` or ``book.pending``, even one with no line or class to carry the null (Events after a failed
    Kalshi read), so a cold desk's is null, never a known 0.

``book.pending[]`` in /api/desk (``pending``)
    The venues with no read yet (``book.missing`` lists the failed ones): the hedge venue before the hedge job's first
    run, the venue_accounts job's venues before its first value (its failed first run included), Kalshi before the
    Kalshi job's first run. Their legs are absent too, and they leave the same figures null. Never a ``REFERENCE_ONLY``
    venue.
"""
from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.paths import DATA_LIVE

LIVE_DIR = Path(os.environ.get('LAB_LIVE_DIR', DATA_LIVE))
HISTORY_DIR = LIVE_DIR / 'venue_equity'
HISTORY_STEP = 300          # seconds between recorded points
HISTORY_DAYS = 8            # kept on disk (the 1W chart plus a day)
BASE_MAX_AGE = 3600         # seconds: a day base older than this before midnight is too old to measure "today" from
READ_TIMEOUT_MS = 5000      # per ccxt call
DEADLINE = 8.0              # seconds for all venue reads together
PERIODS = {'1D': '5Min', '1W': '5Min', '1M': '1D', '3M': '1D', 'ALL': '1D'}
DAILY_PERIODS = {'1M': 30, '3M': 91, 'ALL': None}  # days shown; the daily bars (``daily``), one per UTC midnight
STEP_PCT = 0.20             # a daily change this large is marked as a step (a reset, a deposit), never counted as performance

# account key -> (venue id, env, what the equity history records)
ACCOUNTS = {'okx_demo': ('okx', 'demo', 'equity'), 'binance_testnet': ('binance', 'testnet', 'baseline_pl'),
            'bybit_demo': ('bybit', 'demo', 'equity')}
SERIES = {'okx': 'equity', 'bybit': 'equity', 'binance': 'baseline_pl', 'kalshi': 'equity'}
# Kalshi's series was the cash balance until 2026-09-26 (kalshi.jsonl, left on the volume); it is now the account's
# value, cash + positions (kalshi_trader.account_view ``equity_usd``), in its own file so the two never mix.
HISTORY_FILE = {'kalshi': 'kalshi_equity'}
VENUE_OF_LABEL = {'okx_demo': 'okx', 'bybit_demo': 'bybit', 'binance_testnet': 'binance', 'kalshi_demo': 'kalshi'}
BET_COIN = {'KXBTCD': 'BTC', 'KXBTC': 'BTC', 'KXETHD': 'ETH', 'KXETH': 'ETH'}  # as terminal/service.py
EQUITY_UNDERLYING, EVENTS_UNDERLYING = 'US equity', 'Events'
# book.exposure's line for an Alpaca share position (``asset_class``): a coin ETF's coin (``CRYPTO_ETF``: its exposure
# is the coin's, so it nets with the coin's spot, perps and bets), else its asset class (``ASSET_CLASS``). Every ETF in
# lab.research.registry.ETFS is in one of the two tables (a test holds this), as are USO and HYG; any other symbol (a single
# stock) is US equity. A label fits the exposure panel's name column (64 px on a phone at 500 12.5px Inter, also a
# test): 'Intl equity' and 'Commods', not 'Intl developed' and 'Commodities', which the column cut to "Intl devel…".
ASSET_CLASSES = (EQUITY_UNDERLYING, 'Intl equity', 'EM equity', 'REIT', 'Commods', 'Gold', 'Rates', 'Credit', 'Short vol')
ASSET_CLASS = {
    **dict.fromkeys(('SPY', 'IWM', 'QQQ', 'DIA', 'XLB', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLU', 'XLV', 'XLY'), EQUITY_UNDERLYING),
    **dict.fromkeys(('EFA', 'EWA', 'EWC', 'EWG', 'EWJ', 'EWU'), 'Intl equity'),
    'EEM': 'EM equity', 'VNQ': 'REIT', 'DBC': 'Commods', 'USO': 'Commods', 'GLD': 'Gold',
    **dict.fromkeys(('TLT', 'IEF', 'BIL'), 'Rates'),
    **dict.fromkeys(('LQD', 'HYG'), 'Credit'),
    'SVXY': 'Short vol',  # short VIX futures (the vol-carry ETF): holding it long is short volatility
}
CRYPTO_ETF = {**dict.fromkeys(('IBIT', 'FBTC', 'GBTC', 'BITO'), 'BTC'), **dict.fromkeys(('ETHA', 'FETH', 'ETHE'), 'ETH')}
# book.exposure[].asset_class of a coin's line (Alpaca crypto, a coin ETF, perps, Kalshi crypto bets): the coins roll up
# into one book.classes line. Its children are the majors, then the other coins as one ALTS child.
CRYPTO_CLASS, CRYPTO_MAJORS, ALTS = 'Crypto', ('BTC', 'ETH'), 'Alts'
# The paper book (Alpaca's paper accounts). A leg on any other venue is demo money (OKX and Bybit demo perps, Kalshi demo
# bets and the retired Kalshi demo perps): it counts only in demo_usd, never in paper_usd, and a venue added later is
# demo until it is listed here.
PAPER_VENUES = frozenset({'alpaca'})
# The classes a venue's legs can land in: the demo perps venues hold coins; Kalshi holds coin bets, what is left on its
# retired demo perps, and Events; Alpaca holds coins and shares. While a venue's read fails (book.missing) or has not
# landed yet (book.pending) its legs are not in the netting, so the paper (a PAPER_VENUES venue) or demo figure of
# every class it feeds is unknown (null), not the other venues' sum (``unread``). A venue not listed here could feed
# any class.
FEEDS = {'okx': (CRYPTO_CLASS,), 'bybit': (CRYPTO_CLASS,), 'kalshi': (CRYPTO_CLASS, EVENTS_UNDERLYING), 'alpaca': (CRYPTO_CLASS, *ASSET_CLASSES)}
# Venues the desk reads but cannot trade: no order path, kill switch or limits (docs/architecture/venues.md, the readiness table:
# Binance spot testnet "none: no order path"). Their accounts are served reference-only (account_views) and add no
# exposure leg. A venue leaves this set only with the order path, kill switch and limits that doc asks for.
REFERENCE_ONLY = frozenset({'binance'})
SEED_DRIFT_NOTE = 'testnet balance change since the registered baseline; no order path; not P&L'
NOT_ALPHAS = {'unassigned'}
HEDGE_ALPHA = 'kalshi-hedge'  # the Kalshi-bet hedge's alpha id (lab.desk.alphas.HEDGE)
INSTRUMENTS = ('spot', 'shares', 'perp', 'bets')  # book.exposure[].legs[].instrument
VENUE_INSTRUMENT = {'okx': 'perp', 'bybit': 'perp', 'binance': 'spot'}  # what an account's row is when it names no kind
OFFSET_FLOOR = 0.25  # a shared perp is split only while its owners' targets net to at least this share of their gross

_CLIENTS: dict = {}
_LOCK = threading.Lock()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec='seconds')


def _when(stamp) -> datetime | None:
    if isinstance(stamp, datetime):
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _f(v) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float('inf'), float('-inf')) else None


def _sum(values) -> float | None:
    """The sum, or None when any value is unknown (a partial sum is not the total)."""
    total = 0.0
    for v in values:
        if v is None:
            return None
        total += v
    return total


def _round(v, nd: int = 2):
    return round(v, nd) if v is not None else None


def clean_error(e) -> str:
    """A short error for the payload: no query strings (a signed URL carries its signature there), no newlines."""
    text = e if isinstance(e, str) else f'{type(e).__name__}: {e}'
    return re.sub(r'\s+', ' ', re.sub(r'\?\S*', '?…', text)).strip()[:120]


# ------------------------------------------------------------------ equity history (on the data volume)

def _history_file(venue: str) -> Path:
    return HISTORY_DIR / f'{HISTORY_FILE.get(venue, venue)}.jsonl'


_BOOK_HISTORY_CACHE: dict[str, tuple[float, int, list[list]]] = {}  # venue -> (mtime, size, points)
_BOOK_HISTORY_LOCK = threading.Lock()


def clear_history_cache(venue: str | None = None) -> None:
    """Forget the cached history (tests, or after rewrite)."""
    with _BOOK_HISTORY_LOCK:
        if venue:
            _BOOK_HISTORY_CACHE.pop(venue, None)
        else:
            _BOOK_HISTORY_CACHE.clear()


def history(venue: str) -> list[list]:
    """[[unix s, value], ...] oldest first; empty when nothing was recorded (or the file is unreadable). Cached in
    memory by file mtime and size so repeated reads within a cycle avoid re-parsing multi-week JSONL."""
    path = _history_file(venue)
    try:
        stat = path.stat()
        mtime, size = stat.st_mtime, stat.st_size
    except OSError:
        with _BOOK_HISTORY_LOCK:
            _BOOK_HISTORY_CACHE.pop(venue, None)
        return []
    with _BOOK_HISTORY_LOCK:
        hit = _BOOK_HISTORY_CACHE.get(venue)
        if hit and hit[0] == mtime and hit[1] == size:
            return [list(p) for p in hit[2]]
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            t, v = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(t, (int, float)) and _f(v) is not None:
            out.append([int(t), float(v)])
    with _BOOK_HISTORY_LOCK:
        _BOOK_HISTORY_CACHE[venue] = (mtime, size, out)
    return [list(p) for p in out]


def record_history(venue: str, at, value, now: datetime | None = None) -> bool:
    """Append ``value`` at ``at`` unless the newest point is less than HISTORY_STEP older (or not older at all: a job's
    kept value re-offered after a failed run is never recorded twice). Points older than HISTORY_DAYS are dropped."""
    t, v = _when(at), _f(value)
    if t is None or v is None:
        return False
    ts = int(t.timestamp())
    points = history(venue)
    if points and ts - points[-1][0] < HISTORY_STEP:
        return False
    path = _history_file(venue)
    path.parent.mkdir(parents=True, exist_ok=True)
    cutoff = int(((now or now_utc()) - timedelta(days=HISTORY_DAYS)).timestamp())
    if points and points[0][0] < cutoff - 86400:  # rewrite about once a day
        kept = [p for p in points if p[0] >= cutoff] + [[ts, v]]
        tmp = path.with_suffix('.tmp')
        tmp.write_text(''.join(json.dumps(p) + '\n' for p in kept))
        tmp.replace(path)
    else:
        with path.open('a') as f:
            f.write(json.dumps([ts, v]) + '\n')
    clear_history_cache(venue)
    store_daily(venue)
    return True


def _midnights(points: list[list]) -> list[list]:
    """The daily bars of ``points``: for each UTC midnight in their span, the last read at or before it when at most
    BASE_MAX_AGE older (the day_base rule), stamped at the midnight. A day with no such read has no bar."""
    if not points:
        return []
    out, i, last = [], 0, None
    first = datetime.fromtimestamp(points[0][0], timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    b = int(first.timestamp()) + 86400
    while b <= points[-1][0]:
        while i < len(points) and points[i][0] <= b:
            last, i = points[i], i + 1
        if last and b - last[0] <= BASE_MAX_AGE:
            out.append([b, last[1]])
        b += 86400
    return out


def _daily_file(venue: str) -> Path:
    return HISTORY_DIR / 'daily' / f'{HISTORY_FILE.get(venue, venue)}.jsonl'


def _read_daily(venue: str) -> list[list]:
    try:
        lines = _daily_file(venue).read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            t, v = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(t, (int, float)) and _f(v) is not None:
            out.append([int(t), float(v)])
    return out


def daily(venue: str) -> list[list]:
    """[[midnight unix s, value], ...] oldest first: the stored bars plus those the recorded 5-minute history adds."""
    merged = dict(_read_daily(venue))
    for t, v in _midnights(history(venue)):
        merged.setdefault(t, v)
    return sorted([t, v] for t, v in merged.items())


def store_daily(venue: str) -> None:
    """Append the bars not yet stored (the 5-minute history keeps ``HISTORY_DAYS``; the bars are kept for good)."""
    have = {t for t, _ in _read_daily(venue)}
    new = [p for p in _midnights(history(venue)) if p[0] not in have]
    if new:
        path = _daily_file(venue)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as f:
            f.writelines(json.dumps(p) + '\n' for p in new)


def steps(points: list[list], pct: float = STEP_PCT) -> list[dict]:
    """Markers for the daily changes of at least ``pct`` of the day before: a reset, a deposit or a withdrawal looks like
    this and is not performance. Nothing says which it was; the marker says only that the line stepped."""
    return [{'at': b[0], 'kind': 'step', 'amount': round(b[1] - a[1], 2)} for a, b in zip(points, points[1:])
            if a[1] and abs(b[1] - a[1]) >= pct * abs(a[1])]


def change_ex_markers(points: list[list], markers: list[dict]) -> float | None:
    """Last minus first, less the marked amounts: the performance the line shows without its steps and deposits."""
    if len(points) < 2:
        return None
    return round(points[-1][1] - points[0][1] - sum(m['amount'] for m in markers if points[0][0] < m['at'] <= points[-1][0]), 2)


INVESTED_BASIS = ('gross: the absolute market value of every position on the Alpaca strategy account over its equity; '
                  'ex cash equivalents: the same less the treasury buffer instrument (lab.trading.live.TREASURY_SYMBOL)')


def invested(account: dict | None, positions: list | None) -> dict:
    """``accounts.alpaca_strategy.invested``: how much of the strategy account is at risk, from one account read.
    ``gross_usd`` sums the absolute ``market_value`` of every position (long plus short); ``ex_cash_usd`` leaves out the
    cash equivalents (``cash_equivalents``: the treasury buffer instrument, ``lab.trading.live.TREASURY_SYMBOL``, the one
    place it is named) and ``cash_equivalent_usd`` is what they hold; the ``_pct`` fields are fractions of ``equity_usd``.
    Every figure is null with ``reason`` when the read is not current, a position has no market value or equity is not
    positive: never a partial sum or a false zero. A current read with no positions is 0 invested."""
    from lab.trading import live
    cash_eq = [live.TREASURY_SYMBOL]
    a = account if isinstance(account, dict) else {}
    out = {'gross_usd': None, 'gross_pct': None, 'ex_cash_usd': None, 'ex_cash_pct': None, 'cash_equivalent_usd': None,
           'cash_equivalents': cash_eq, 'equity_usd': None, 'as_of': a.get('asOf'), 'source': 'Alpaca paper account read (account job)',
           'basis': INVESTED_BASIS, 'reason': None}
    if a.get('status') != 'current' or a.get('error'):
        return out | {'reason': 'the account was not read' if a.get('error') or a.get('status') == 'failed' else 'no current account read'}
    equity = _f(a.get('equity'))
    rows = [p for p in positions or [] if isinstance(p, dict)]
    values = [(str(p.get('symbol') or '').upper(), _f(p.get('market_value'))) for p in rows]
    missing = sorted(sym for sym, v in values if v is None)
    if missing:
        return out | {'equity_usd': equity, 'reason': f"no market value for {', '.join(missing[:5])}"}
    gross = sum(abs(v) for _, v in values)
    cash = sum(abs(v) for sym, v in values if sym in cash_eq)
    ok = equity is not None and equity > 0
    return out | {'gross_usd': round(gross, 2), 'ex_cash_usd': round(gross - cash, 2), 'cash_equivalent_usd': round(cash, 2),
                  'equity_usd': equity, 'gross_pct': round(gross / equity, 6) if ok else None,
                  'ex_cash_pct': round((gross - cash) / equity, 6) if ok else None,
                  'reason': None if ok else 'account equity is not positive'}


RANGE_GAP_DAYS = 5  # a benchmark close more than this many days before a range end does not stand for it
SPY_BASIS = 'price return of SPY closes (SIP, IEX fallback; split-adjusted, dividends not added), last close on or before each end'


def _close_on_or_before(closes: dict, day: str) -> tuple | None:
    before = [d for d in closes if d <= day]
    if not before:
        return None
    d = max(before)
    return (d, closes[d]) if (date.fromisoformat(day) - date.fromisoformat(d)).days <= RANGE_GAP_DAYS else None


def range_benchmarks(body: dict | None, closes: dict | None, tbill_rows: list | None) -> dict:
    """What a daily ``/api/equity`` range (``1M``, ``3M``, ``ALL``; ``venue`` alpaca or total) adds: ``change_return``,
    the range's ``change`` (already without its marked flows) over its first point's value, and ``benchmarks``
    ``{start, end, spy, tbills}`` over the same first and last days: ``spy`` ``{return, start, end, source, basis,
    reason}`` from ``closes`` (``{date: close}``, the forward benchmark job's SPY closes; never fetched here) and
    ``tbills`` ``{return, days, source, basis, reason}``, simple interest from the drift job's DTB3 rows
    (``lab.research.drift.accrual``). A number that cannot be computed is null with its ``reason``."""
    from lab.research import drift
    b = body if isinstance(body, dict) else {}
    pts = [p for p in b.get('points') or [] if isinstance(p, list) and len(p) == 2 and _f(p[1]) is not None]
    spy = {'return': None, 'start': None, 'end': None, 'source': 'forward_benchmark job (Alpaca SIP daily bars)', 'basis': SPY_BASIS,
           'reason': None}
    tbills = {'return': None, 'days': None, 'source': drift.TBILL_SOURCE,
              'basis': f'simple interest, actual/{drift.DAY_COUNT}, each calendar day at the latest {drift.SERIES} rate', 'reason': None}
    if len(pts) < 2:
        why = 'fewer than two daily points in the range'
        return {'change_return': None, 'change_return_reason': why,
                'benchmarks': {'start': None, 'end': None, 'spy': spy | {'reason': why}, 'tbills': tbills | {'reason': why}}}
    first, last = (datetime.fromtimestamp(pts[i][0], timezone.utc).date().isoformat() for i in (0, -1))
    base, change = _f(pts[0][1]), _f(b.get('change'))
    ret = round(change / base, 6) if change is not None and base and base > 0 else None
    ret_reason = None if ret is not None else ('no change served for the range' if change is None else 'the first point is not positive')
    prices = {d: _f(c) for d, c in (closes or {}).items() if isinstance(d, str) and (_f(c) or 0) > 0}
    a, z = _close_on_or_before(prices, first), _close_on_or_before(prices, last)
    if not prices:
        spy['reason'] = 'the forward benchmark job has published no SPY closes (failed, not run, or no sleeve declares SPY)'
    elif not a or not z:
        spy['reason'] = (f"no SPY close within {RANGE_GAP_DAYS} days before {first if not a else last} "
                         f"(closes {min(prices)} to {max(prices)})")
    else:
        spy.update({'return': round(z[1] / a[1] - 1, 6), 'start': a[0], 'end': z[0]})
    cash = drift.accrual(tbill_rows or [])(date.fromisoformat(first).toordinal(), date.fromisoformat(last).toordinal())
    if cash is None:
        tbills['reason'] = f'no {drift.SERIES} read yet by the drift job' if not tbill_rows else f'the {drift.SERIES} rows do not cover the range'
    else:
        tbills.update({'return': round(cash, 6), 'days': (date.fromisoformat(last) - date.fromisoformat(first)).days})
    return {'change_return': ret, 'change_return_reason': ret_reason,
            'benchmarks': {'start': first, 'end': last, 'spy': spy, 'tbills': tbills}}


def day_start(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def day_base(points: list[list], now: datetime) -> dict | None:
    """The UTC day's base: the last point at or before 00:00 UTC, if at most BASE_MAX_AGE older; else None."""
    midnight = int(day_start(now).timestamp())
    before = [p for p in points if p[0] <= midnight]
    if not before or midnight - before[-1][0] > BASE_MAX_AGE:
        return None
    t, v = before[-1]
    return {'at': iso(datetime.fromtimestamp(t, timezone.utc)), 'value': v}


def equity_view(venue: str, period: str = '1D', now: datetime | None = None) -> dict:
    """GET /api/equity?venue=<venue>: the recorded values in the Alpaca endpoint's shape. 1D starts at the day's base
    (or midnight when there is none); 1W covers the last 7 days and is measured from its first point."""
    if venue not in SERIES:
        raise ValueError(f"venue is one of alpaca, {', '.join(SERIES)}")
    if period not in PERIODS:
        raise ValueError(f"period is one of {', '.join(PERIODS)} for venue {venue}")
    now = now or now_utc()
    points = history(venue)
    markers: list[dict] = []
    first_at = None
    if period in DAILY_PERIODS:
        bars = daily(venue)
        if points and (not bars or points[-1][0] > bars[-1][0]):
            bars = bars + [points[-1]]  # the latest read ends the line, with its own time
        first_at = iso(datetime.fromtimestamp(bars[0][0], timezone.utc)) if bars else None
        days = DAILY_PERIODS[period]
        shown = [p for p in bars if days is None or p[0] >= int((now - timedelta(days=days)).timestamp())]
        shown_at = {p[0] for p in shown}
        markers = [m for m in steps(bars) if m['at'] in shown_at]
        base_value = shown[0][1] if shown else None
    elif period == '1D':
        base = day_base(points, now)
        start = int((_when(base['at']) if base else day_start(now)).timestamp())
        shown = [p for p in points if p[0] >= start]
        base_value = base['value'] if base else None
    else:
        shown = [p for p in points if p[0] >= int((now - timedelta(days=7)).timestamp())]
        base_value = shown[0][1] if shown else None
    last = shown[-1][1] if shown else None
    out = {'venue': venue, 'series': SERIES[venue], 'period': period, 'timeframe': PERIODS[period], 'points': shown,
           'base_value': base_value, 'day_change': round(last - base_value, 2) if last is not None and base_value is not None else None,
           'at': iso(now)}
    if period in DAILY_PERIODS:
        out |= {'first_at': first_at, 'markers': markers, 'change': change_ex_markers(shown, markers), 'basis': DAILY_BASIS}
    if venue in REFERENCE_ONLY:  # the curve is the testnet's seed drifting (account_views' seed_drift), never P&L
        out |= {'status': 'reference_only', 'note': SEED_DRIFT_NOTE}
    return out


def bars_view(venue: str) -> dict:
    """A venue's daily bars and their steps, for ``total_view``: the bars only, never the latest read (the total adds the
    accounts' bars of the same day)."""
    bars = daily(venue)
    return {'points': bars, 'markers': steps(bars)}


DAILY_BASIS = 'the last recorded read of each UTC day, then the latest read; no day is filled in'
TOTAL_NAMES = {'alpaca': 'Alpaca paper', 'okx': 'OKX demo', 'bybit': 'Bybit demo', 'kalshi': 'Kalshi demo'}


def total_view(parts: dict[str, dict | None], period: str = 'ALL', now: datetime | None = None) -> dict:
    """GET /api/equity?venue=total: the accounts' daily bars added on the days every account that has a history has a
    bar, from the first such day. ``parts`` maps an account to its ``ALL`` view (``equity_view``, or the Alpaca
    endpoint's) or None when its read failed. An account without a bar is named in ``excluded`` with why, never
    counted as zero; the Binance testnet (seed drift) and the Kalshi paper book (a simulation) are never added."""
    if period not in ('1W', '1M', '3M', 'ALL'):
        raise ValueError('period is one of 1W, 1M, 3M, ALL for venue total (the total is daily)')
    now = now or now_utc()
    have, excluded = {}, []
    for name, view in parts.items():
        pts = [p for p in (view or {}).get('points') or [] if isinstance(p, list) and len(p) == 2]
        if pts:
            have[name] = {p[0] // 86400 * 86400: p[1] for p in pts}  # by UTC day: Alpaca stamps its bars 00:00 or 01:00 UTC
        else:
            excluded.append({'venue': name, 'reason': 'no recorded equity yet' if view is not None else 'the read failed'})
    failed = [e['venue'] for e in excluded if e['reason'] == 'the read failed']
    if failed:  # a total that silently lost an account is wrong: serve none and say which read failed
        have = {}
    days = sorted(set.intersection(*(set(d) for d in have.values()))) if have else []
    total = [[t, round(sum(d[t] for d in have.values()), 2)] for t in days]
    span = {'1W': 7, '1M': 30, '3M': 91, 'ALL': None}[period]
    shown = [p for p in total if span is None or p[0] >= int((now - timedelta(days=span)).timestamp())]
    shown_at = {p[0] for p in shown}
    markers = sorted(({'at': m['at'] // 86400 * 86400, 'kind': m['kind'], 'amount': m['amount'], 'venue': n}
                      for n, v in parts.items() if n in have for m in (v or {}).get('markers') or [] if m['at'] // 86400 * 86400 in shown_at),
                     key=lambda m: m['at'])
    accounts = [{'venue': n, 'name': TOTAL_NAMES.get(n, n), 'first_at': iso(datetime.fromtimestamp(min(d), timezone.utc)),
                 'at': iso(datetime.fromtimestamp(max(d), timezone.utc))} for n, d in have.items()]
    names = ', '.join(a['name'] for a in accounts)
    return {'venue': 'total', 'series': 'equity', 'period': period, 'timeframe': '1D', 'points': shown,
            'base_value': shown[0][1] if shown else None,
            'first_at': iso(datetime.fromtimestamp(days[0], timezone.utc)) if days else None,
            'markers': markers, 'change': change_ex_markers(shown, markers), 'accounts': accounts, 'excluded': excluded,
            'label': f'Total of {names}: paper and demo money, not real' if accounts else None,
            'unavailable': f"{', '.join(TOTAL_NAMES.get(v, v) for v in failed)}: read failed, no total" if failed else None,
            'basis': "the sum of each account's daily bar, on the days all of them have one; no day is filled in", 'at': iso(now)}


# ------------------------------------------------------------------ venue reads (the venue_accounts job)

def hedge_key() -> str | None:
    """The account key whose account the hedge job reads every minute (``okx_demo``; ``bybit_demo`` under
    ``PERPS_VENUE=bybit``), or None when the hedge job is not reading one (off, or rolled back to Kalshi perps)."""
    from lab.trading import perps
    from lab.predmarkets import kalshi_perps
    if os.environ.get('KALSHI_HEDGE', '1') != '1' or kalshi_perps.trading_enabled() or perps.venue_id() not in perps.VENUES:
        return None
    return perps.label()


def _timeout(ex) -> None:
    try:
        ex.timeout = READ_TIMEOUT_MS
    except Exception:
        pass


def _perps_client(vid: str):
    with _LOCK:
        if vid not in _CLIENTS:
            from lab.trading.perps import DemoPerps
            c = DemoPerps(vid=vid)
            _timeout(c.v.ex)
            _CLIENTS[vid] = c
        return _CLIENTS[vid]


def _binance_client():
    with _LOCK:
        if 'binance' not in _CLIENTS:
            from lab import venues
            v = venues.get('binance')
            _timeout(v.ex)
            _CLIENTS['binance'] = v
        return _CLIENTS['binance']


NO_KEYS = {'no_keys': True}


def read_perps(vid: str, client=None) -> dict:
    """A demo perps account (USDT-margined swaps): USDT equity, open P&L and positions in coins."""
    from lab import venues
    if client is None and venues.missing_credentials(vid):
        return NO_KEYS
    c = client or _perps_client(vid)
    acct = c.account()
    sizes = {i.symbol: i.contract_size for i in c.instruments().values()}
    rows = []
    for p in c.positions():
        raw = p.raw or {}
        size = sizes.get(p.symbol)
        coins = p.qty * size if size else None
        mark = next((_f(raw[k]) for k in ('markPx', 'markPrice') if _f(raw.get(k)) is not None), None)
        value = coins * mark if coins is not None and mark is not None else (
            abs(_f(p.market_value)) * (1 if p.qty > 0 else -1) if _f(p.market_value) is not None else None)
        rows.append({'symbol': raw.get('instId') or raw.get('symbol') or p.symbol, 'coin': p.symbol.split('/')[0], 'kind': 'perp',
                     'side': 'long' if p.qty > 0 else 'short', 'qty': abs(coins) if coins is not None else None, 'avg': _f(p.avg_price),
                     'mark': mark, 'value': value, 'pnl': _f(p.unrealized_pnl)})
    return {'equity': _f(acct.get('equity')), 'open_pl': _round(_sum(r['pnl'] for r in rows)), 'baseline_pl': None, 'positions': rows}


def read_binance(client=None) -> dict:
    """The Binance spot testnet: P&L since the baseline (the venue's seed is not ours) and the balance changes since it."""
    from lab import venues
    if client is None and venues.missing_credentials('binance'):
        return NO_KEYS
    v = client or _binance_client()
    pl = v.equity_vs_baseline()
    rows = [{'symbol': p.symbol, 'coin': (p.raw or {}).get('currency') or p.symbol.split('/')[0], 'kind': 'spot',
             'side': 'long' if p.qty > 0 else 'short', 'qty': abs(p.qty), 'avg': None, 'mark': _f((p.raw or {}).get('last')),
             'value': _f(p.market_value), 'pnl': None} for p in v.positions()]
    return {'equity': None, 'open_pl': None, 'baseline_pl': _f(pl), 'positions': rows}


READERS = {'okx_demo': lambda: read_perps('okx'), 'bybit_demo': lambda: read_perps('bybit'), 'binance_testnet': read_binance}


def read_all(readers: dict, deadline: float = DEADLINE) -> dict:
    """Run the readers in parallel; one that raises or has not answered by ``deadline`` gets ``{'error': ...}``."""
    if not readers:
        return {}
    pool = ThreadPoolExecutor(max_workers=len(readers), thread_name_prefix='venue-read')
    futures = {k: pool.submit(fn) for k, fn in readers.items()}
    done, _ = wait(list(futures.values()), timeout=deadline)
    pool.shutdown(wait=False)
    out = {}
    for k, f in futures.items():
        if f not in done:
            out[k] = {'error': f'no answer within {deadline:g}s'}
        elif f.exception() is not None:
            out[k] = {'error': clean_error(f.exception())}
        else:
            out[k] = f.result()
    return out


def no_keys_view(env: str) -> dict:
    return {'env': env, 'at': None, 'equity': None, 'day_pl': None, 'open_pl': None, 'baseline_pl': None, 'error': 'no keys',
            'keys': False, 'positions': []}


def failed_view(env: str, error: str, failed_at, last_ok_at=None) -> dict:
    """The Kalshi rule: what failed and when, the last good read's time, and no figures."""
    return {'env': env, 'keys': True, 'error': clean_error(error), 'failed_at': failed_at, 'last_ok_at': last_ok_at}


def job(prev: dict | None = None, hedge_job: dict | None = None, kalshi_job: dict | None = None, now: datetime | None = None,
        readers: dict | None = None, deadline: float = DEADLINE) -> dict:
    """The ``venue_accounts`` job (every minute): read the accounts the hedge job does not read, record every account's
    value in the equity history (the hedge venue's from the hedge job's read, Kalshi's from the Kalshi job's) and the
    UTC day's bases. ``prev`` is the job's previous value (its good reads give ``last_ok_at`` to a failed one)."""
    now = now or now_utc()
    readers = READERS if readers is None else readers
    skip = hedge_key()
    raw = read_all({k: fn for k, fn in readers.items() if k != skip and k in ACCOUNTS}, deadline)
    before = (prev or {}).get('accounts') or {}
    accounts = {}
    for key, snap in raw.items():
        _, env, series = ACCOUNTS[key]
        if snap is NO_KEYS or (isinstance(snap, dict) and snap.get('no_keys')):
            accounts[key] = no_keys_view(env)
        elif not isinstance(snap, dict) or snap.get('error'):
            p = before.get(key) or {}
            last_ok = p.get('at') if p.get('keys') and not p.get('error') else p.get('last_ok_at')
            accounts[key] = failed_view(env, (snap or {}).get('error') or 'no answer', iso(now), last_ok)
        else:
            accounts[key] = {'env': env, 'at': iso(now), **{k: snap.get(k) for k in ('equity', 'open_pl', 'baseline_pl')},
                             'error': None, 'keys': True, 'positions': snap.get('positions') or []}
            record_history(ACCOUNTS[key][0], now, snap.get(series), now)
    hedge_acct = ((hedge_job or {}).get('value') or {}).get('account') if isinstance((hedge_job or {}).get('value'), dict) else None
    if skip and isinstance(hedge_acct, dict) and not hedge_acct.get('error') and hedge_acct.get('venue') == skip:
        record_history(VENUE_OF_LABEL[skip], hedge_acct.get('at'), hedge_acct.get('equity'), now)
    kalshi = (kalshi_job or {}).get('value')
    if isinstance(kalshi, dict) and not kalshi.get('error') and not (kalshi_job or {}).get('error'):
        bal = kalshi.get('balance') or {}
        if bal.get('confirmed', True):  # a read the demo API's stale snapshots may have garbled is not recorded
            record_history('kalshi', kalshi.get('at'), bal.get('equity_usd'), now)
    bases = {v: day_base(history(v), now) for v in SERIES}
    return {'at': iso(now), 'accounts': accounts, 'bases': bases}


# ------------------------------------------------------------------ the desk views

def _perp_rows(acct: dict) -> list[dict]:
    """The hedge job's account rows (``lab.trading.perps.account_view``) in this module's position shape."""
    rows = []
    for p in acct.get('positions') or []:
        if not isinstance(p, dict):
            continue
        coins, mark = _f(p.get('coins')), _f(p.get('mark'))
        short = str(p.get('side')).upper() == 'SHORT'
        notional = _f(p.get('notional'))
        value = coins * mark if coins is not None and mark is not None else (abs(notional) * (-1 if short else 1) if notional is not None else None)
        rows.append({'symbol': p.get('ticker') or p.get('symbol'), 'coin': p.get('coin'), 'kind': 'perp', 'side': 'short' if short else 'long',
                     'qty': abs(coins) if coins is not None else None, 'avg': _f(p.get('entry_price')), 'mark': mark, 'value': value,
                     'pnl': _f(p.get('pnl'))})
    return rows


def last_recorded_at(venue: str) -> str | None:
    points = history(venue)
    return iso(datetime.fromtimestamp(points[-1][0], timezone.utc)) if points else None


def hedge_account(hedge_job: dict | None) -> tuple[str, dict] | None:
    """(account key, internal snapshot) of the venue the hedge job reads, from that job; None before its first run.
    A failed read's ``last_ok_at`` is the job's last good account read, else the newest recorded history point."""
    key = hedge_key()
    if not key:
        return None
    env = ACCOUNTS[key][1]
    hedge_job = hedge_job or {}
    value = hedge_job.get('value') if isinstance(hedge_job.get('value'), dict) else None
    acct = (value or {}).get('account') if isinstance((value or {}).get('account'), dict) else None
    good_at = acct.get('at') if acct and not acct.get('error') and acct.get('equity') is not None else None
    if hedge_job.get('error') and hedge_job.get('at'):
        return key, failed_view(env, hedge_job['error'], hedge_job['at'], good_at or last_recorded_at(VENUE_OF_LABEL[key]))
    if value is None:
        return None
    if value.get('status') == 'not_configured':
        return key, no_keys_view(env)
    if acct and acct.get('venue') not in (None, key):
        return None
    if not acct or acct.get('error'):
        why = (acct or {}).get('error') or value.get('reason') or value.get('status') or 'account not read'
        return key, failed_view(env, why, hedge_job.get('at'), last_recorded_at(VENUE_OF_LABEL[key]))
    rows = _perp_rows(acct)
    return key, {'env': env, 'at': acct.get('at'), 'equity': _f(acct.get('equity')), 'open_pl': _round(_sum(r['pnl'] for r in rows)),
                 'baseline_pl': None, 'error': None, 'keys': True, 'positions': rows}


def snapshots(accounts_job: dict | None, hedge_job: dict | None) -> dict:
    """Every account's internal snapshot (positions keep ``coin`` and ``kind``): the venue_accounts job's reads plus the
    hedge job's venue. Before the job's first run the accounts it reads are absent (None in the payload); when its
    latest run failed as a whole, each of them is a failed read (``failed_at``: when it failed, ``last_ok_at``: its last read)."""
    accounts_job = accounts_job or {}
    out = dict(((accounts_job.get('value') or {}).get('accounts') or {}))
    if accounts_job.get('error') and accounts_job.get('at'):
        for k, s in list(out.items()):
            if isinstance(s, dict) and s.get('keys') is not False:
                last_ok = s.get('at') if not s.get('error') else s.get('last_ok_at')
                out[k] = failed_view(ACCOUNTS[k][1], accounts_job['error'], accounts_job['at'], last_ok)
    key = hedge_key()
    hedged = hedge_account(hedge_job)
    if hedged:
        out[hedged[0]] = hedged[1]
    elif key:
        out.pop(key, None)
    return out


def perp_owners(coin: str, hedge_value: dict | None, sleeves: dict | None) -> list[tuple[str | None, float | None]]:
    """Who a perps position in ``coin`` on the hedge venue belongs to, as (alpha, share) pairs. The hedge job's target
    in a coin is mirror - exposure (``lab.trading.perps``): the Kalshi-bet hedge (``HEDGE_ALPHA``) owns -exposure and the crypto
    sleeves own the mirror, pro rata by their targets in the coin (as the mirror sizes them). A perp that does both
    belongs to all of them. Shares are an owner's signed target over the net target (as ``split`` does), so the parts
    add up to the position: a hedge short inside a mirror long is a negative part. When the owners' targets nearly
    offset (net below ``OFFSET_FLOOR`` of gross) no split is honest: the owners are listed with share None (their parts
    unknown, never a guess). One unattributed share when neither holds the coin, or the mirror does but no sleeve
    targets it."""
    hv = hedge_value if isinstance(hedge_value, dict) else {}
    product = f'{coin}-USD'
    bets = _f((hv.get('exposure') or {}).get(product)) or 0.0
    mirror = _f((hv.get('mirror') or {}).get(product)) or 0.0
    parts: dict[str, float] = {}
    if mirror:
        targets = {n: _f(((s or {}).get('targets') or {}).get(f'{coin}/USD')) for n, s in (sleeves or {}).items()
                   if isinstance(s, dict) and s.get('unit') == 'usd'}
        targets = {n: t for n, t in targets.items() if t}
        total = sum(targets.values())
        if not targets or not total:
            return [(None, 1.0)]
        parts = {n: mirror * t / total for n, t in sorted(targets.items())}
    if bets:
        parts[HEDGE_ALPHA] = -bets
    if not parts:
        return [(None, 1.0)]
    if len(parts) == 1:
        return [(next(iter(parts)), 1.0)]
    net, gross = sum(parts.values()), sum(abs(x) for x in parts.values())
    if abs(net) < OFFSET_FLOOR * gross:
        return [(a, None) for a in parts]
    return [(a, x / net) for a, x in parts.items()]


def instrument(r: dict, venue: str) -> str | None:
    """What an account row holds: its own ``kind``, else what the venue's account trades (``VENUE_INSTRUMENT``)."""
    return r.get('kind') or VENUE_INSTRUMENT.get(venue)


def todays_base(base: dict | None, read_at, now: datetime | None = None) -> float | None:
    """The base value ``day_pl`` may be measured from: only a base recorded within BASE_MAX_AGE before the latest
    00:00 UTC (the later of now and the read's time), and only for a read taken after that midnight. A base the
    venue_accounts job kept from an earlier day (the job failing, or the minute after midnight before it runs) is
    not today's: None."""
    t = _when((base or {}).get('at'))
    read = _when(read_at)
    ref = max(x for x in (now or now_utc(), read) if x is not None)
    midnight = day_start(ref)
    if t is None or read is None or not (midnight - timedelta(seconds=BASE_MAX_AGE) <= t <= midnight) or read < midnight:
        return None
    return _f(base.get('value'))


def position_owners(r: dict, venue: str, hedge_value: dict | None, sleeves: dict | None) -> list[str]:
    """The alpha ids a position belongs to (``[]`` when unknown): a perp on the hedge venue by ``perp_owners``."""
    if instrument(r, venue) != 'perp' or venue != VENUE_OF_LABEL.get((hedge_value or {}).get('venue')):
        return []
    return [a for a, _ in perp_owners(r.get('coin'), hedge_value, sleeves) if a]


def reference_view(env: str, at, usd, coins) -> dict:
    """A good read of a ``REFERENCE_ONLY`` venue's account: no positions and no P&L (nothing we did moved it), only the
    balance change since the registered baseline as ``seed_drift`` (``usd``: valued at today's prices; ``coins``: how
    many coins moved by at least $10). ``equity``, ``open_pl``, ``error`` and ``keys`` keep the other accounts' shape.
    The staging replay rebuilds the same view from production's snapshot (terminal/service.py ``replay_desk``)."""
    return {'env': env, 'at': at, 'status': 'reference_only', 'equity': None, 'day_pl': None, 'open_pl': None,
            'baseline_pl': None, 'error': None, 'keys': True, 'positions': [],
            'seed_drift': {'usd': _round(_f(usd)), 'coins': coins, 'note': SEED_DRIFT_NOTE}}


def account_views(snaps: dict, bases: dict | None, hedge_value: dict | None, sleeves: dict | None, now: datetime | None = None) -> dict:
    """``accounts.okx_demo`` / ``.binance_testnet`` / ``.bybit_demo`` for /api/desk (None before the first read). Each
    position carries ``owners`` (every alpha it belongs to; ``[]`` when unknown) and ``alpha`` (the owner when there is
    exactly one, else null: the OKX mirror perps are shared by the crypto sleeves, and by the Kalshi-bet hedge when it
    holds the same coin). A ``REFERENCE_ONLY`` venue's good read is ``reference_view``."""
    out = {}
    for key, (venue, env, series) in ACCOUNTS.items():
        s = snaps.get(key)
        if not isinstance(s, dict):
            out[key] = None
            continue
        if s.get('error'):
            out[key] = no_keys_view(env) if s.get('keys') is False else {k: s.get(k) for k in ('env', 'keys', 'error', 'failed_at', 'last_ok_at')}
            continue
        if venue in REFERENCE_ONLY:
            out[key] = reference_view(env, s.get('at'), s.get('baseline_pl'), len(s.get('positions') or []))
            continue
        base = todays_base((bases or {}).get(venue), s.get('at'), now)
        now_value = _f(s.get(series))
        positions = []
        for r in s.get('positions') or []:
            owners = position_owners(r, venue, hedge_value, sleeves)
            positions.append({k: r.get(k) for k in ('symbol', 'side', 'qty', 'avg', 'mark', 'value', 'pnl')}
                             | {'alpha': owners[0] if len(owners) == 1 else None, 'owners': owners})
        out[key] = {'env': env, 'at': s.get('at'), 'equity': s.get('equity'),
                    'day_pl': round(now_value - base, 2) if now_value is not None and base is not None else None,
                    'open_pl': s.get('open_pl'), 'baseline_pl': s.get('baseline_pl'), 'error': None, 'keys': True, 'positions': positions}
    return out


def split(value, owners: list, targets: dict) -> list[tuple[str | None, float | None]]:
    """``value`` split among a position's ``owners`` pro rata by each owner's target (``targets``: owner -> signed
    target, shares or USD). One owner takes all; unknown or zero targets leave it unattributed (never an equal guess)."""
    owners = [o for o in owners or [] if o not in NOT_ALPHAS] or [None]
    if len(owners) == 1:
        return [(owners[0], value)]
    t = [targets.get(o) for o in owners]
    total = sum(x for x in t if x is not None) if all(x is not None for x in t) else 0
    if not total:
        return [(None, value)]
    return [(o, value * x / total if value is not None else None) for o, x in zip(owners, t)]


def _sym(s) -> str:
    return str(s or '').replace('/', '')


def coin_of_alpaca(symbol: str) -> str:
    s = _sym(symbol)
    return s[:-3] if s.endswith('USD') and len(s) > 3 else s


def asset_class(symbol) -> str:
    """The ``book.exposure`` line of an Alpaca share position: a coin ETF's coin (``CRYPTO_ETF``), else its asset class
    (``ASSET_CLASS``; US equity when not listed)."""
    s = _sym(symbol).strip().upper()
    return CRYPTO_ETF.get(s) or ASSET_CLASS.get(s, EQUITY_UNDERLYING)


def holdings(alpaca_positions, sleeves, kalshi, sources, snaps, hedge_value) -> list[dict]:
    """Every position on every real account, split by owner: ``{venue, alpha, symbol, underlying, instrument, usd, pnl,
    day_pnl, bet_coin}``. Alpaca splits a shared position by the sleeves' targets (shares under ``asset_class``);
    Kalshi bets belong to the scanner that ordered them (``kalshi_trading.sources``); perps on the hedge venue to
    ``perp_owners``. A ``REFERENCE_ONLY`` venue holds nothing of ours: none of its balance changes is a holding."""
    out = []
    targets = {n: {_sym(k): _f(v) for k, v in ((s or {}).get('targets') or {}).items()} for n, s in (sleeves or {}).items() if isinstance(s, dict)}
    for p in alpaca_positions or []:
        if not isinstance(p, dict):
            continue
        crypto = p.get('asset_class') == 'crypto'
        sym = _sym(p.get('symbol'))
        owners = p.get('owners') or []
        for alpha, share in split(1.0, owners, {o: (targets.get(o) or {}).get(sym) for o in owners}):
            scale = lambda k, share=share: _f(p.get(k)) * share if _f(p.get(k)) is not None else None
            out.append({'venue': 'alpaca', 'alpha': alpha, 'symbol': p.get('symbol'), 'underlying': coin_of_alpaca(sym) if crypto else asset_class(sym),
                        'instrument': 'spot' if crypto else 'shares', 'usd': scale('market_value'), 'pnl': scale('unrealized_pl'),
                        'day_pnl': scale('unrealized_intraday_pl')})
    if isinstance(kalshi, dict) and not kalshi.get('error'):
        for p in kalshi.get('positions') or []:
            if not isinstance(p, dict):
                continue
            coin = BET_COIN.get(str(p.get('ticker') or '').split('-')[0])
            out.append({'venue': 'kalshi', 'alpha': (sources or {}).get(p.get('ticker')), 'symbol': p.get('ticker'),
                        'underlying': coin or EVENTS_UNDERLYING, 'instrument': 'bets', 'usd': _f(p.get('value')), 'pnl': _f(p.get('pnl')),
                        'day_pnl': None, 'bet_coin': coin})
    hedge_venue = VENUE_OF_LABEL.get((hedge_value or {}).get('venue'))
    for key, s in (snaps or {}).items():
        if not isinstance(s, dict) or s.get('error') or key not in ACCOUNTS or ACCOUNTS[key][0] in REFERENCE_ONLY:
            continue
        venue = ACCOUNTS[key][0]
        for r in s.get('positions') or []:
            kind = instrument(r, venue)
            owners = perp_owners(r.get('coin'), hedge_value, sleeves) if venue == hedge_venue and kind == 'perp' else [(None, 1.0)]
            for alpha, share in owners:
                out.append({'venue': venue, 'alpha': alpha, 'symbol': r.get('symbol'), 'underlying': r.get('coin'), 'instrument': kind,
                            'usd': r['value'] * share if r.get('value') is not None and share is not None else None,
                            'pnl': r['pnl'] * share if r.get('pnl') is not None and share is not None else None, 'day_pnl': None})
    return out


def netted(items: list[dict], hedge_rows: list | None, hedge_value: dict | None, prices: dict | None = None) -> dict[str, list[tuple]]:
    """Every underlying's legs, unrounded: ``{underlying: [(venue, alpha, instrument, usd, symbol), ...]}`` in the order
    ``exposure`` lists them (``usd`` None when unknown). Kalshi crypto bets count at the hedge's model delta (coins x
    price), and what is left on the retired Kalshi demo perps counts too (until flat). A ``REFERENCE_ONLY`` venue's item
    is never a leg (``holdings`` gives none; one passed in is dropped). A paper leg is one position's part (its key holds
    the symbol); a demo leg is one per venue, alpha and instrument, and ``symbol`` is the one instrument it holds, else
    None (critique round 3, rank 10)."""
    hv = hedge_value if isinstance(hedge_value, dict) else {}
    spots = {str(k).split('-')[0]: _f(v) for k, v in (hv.get('spots') or {}).items() if _f(v)}
    price = lambda c: spots.get(c) or (prices or {}).get(c)
    legs: dict[tuple, float | None] = {}
    named: dict[tuple, set] = {}
    order: list[tuple] = []

    def add(underlying, venue, alpha, instrument, usd, symbol=None):
        key = (underlying, venue, alpha, instrument, symbol if is_paper(venue) else None)
        if key not in legs:
            order.append(key)
            legs[key], named[key] = 0.0, set()
        legs[key] = None if legs[key] is None or usd is None else legs[key] + usd
        named[key].add(symbol)

    items = [i for i in items if i.get('venue') not in REFERENCE_ONLY]
    for i in items:
        if i.get('bet_coin'):
            continue  # crypto bets count at their model delta below
        add(i['underlying'], i['venue'], i['alpha'], i['instrument'], i['usd'], i.get('symbol'))
    bet_sources: dict[str, set] = {}
    for i in items:
        if i.get('bet_coin'):
            bet_sources.setdefault(i['bet_coin'], set()).add(i['alpha'])
    for row in hedge_rows or []:
        if not isinstance(row, dict):
            continue
        coin, px = row.get('coin'), price(row.get('coin'))
        if row.get('bets'):
            owners = bet_sources.get(coin) or set()
            # a row whose hedge state is unknown (a failed hedge or Kalshi read) has no current delta: an unknown leg
            coins = _f(row.get('bet_coins')) if row.get('state') != 'unknown' else None
            bets = row['bets'] if isinstance(row['bets'], list) else []
            add(coin, 'kalshi', next(iter(owners)) if len(owners) == 1 else None, 'bets',
                coins * px if coins is not None and px else None, bets[0] if len(bets) == 1 else None)
            bet_sources.pop(coin, None)
        if row.get('kalshi_perp_contracts'):
            # hedge.coins' perp_coins = the hedge venue's coins + what is left on the retired Kalshi demo perps
            on_venue = sum(_f(p.get('coins')) or 0.0 for p in ((hv.get('account') or {}).get('positions') or [])
                           if isinstance(p, dict) and p.get('coin') == coin)
            left = (_f(row.get('perp_coins')) or 0.0) - on_venue
            add(coin, 'kalshi', HEDGE_ALPHA, 'perp', left * px if px else None)  # venue kalshi: the retired demo perps
    for coin, owners in bet_sources.items():  # bets the hedge view has no delta for (before its first run): unknown
        add(coin, 'kalshi', next(iter(owners)) if len(owners) == 1 else None, 'bets', None)
    rows: dict[str, list[tuple]] = {}
    for key in order:
        underlying, venue, alpha, instrument, _ = key
        if underlying:
            symbol = next(iter(named[key])) if len(named[key]) == 1 else None
            rows.setdefault(underlying, []).append((venue, alpha, instrument, legs[key], symbol))
    return rows


def is_paper(venue) -> bool:
    """A leg on the paper book (``PAPER_VENUES``); any other venue's leg is demo money."""
    return venue in PAPER_VENUES


def line_class(underlying) -> str:
    """``book.exposure[].asset_class``: a share class line or ``Events`` is its own class; every other line is a coin's
    (``holdings`` gives an Alpaca share its class or its coin ETF's coin, and Kalshi a coin or Events), so ``Crypto``."""
    return underlying if underlying in ASSET_CLASSES or underlying == EVENTS_UNDERLYING else CRYPTO_CLASS


def _money(legs: list[tuple], paper: bool) -> float | None:
    """The unrounded sum of a line's paper (or demo) legs: 0 when it has none, None when one is unknown."""
    return _sum(usd for venue, _, _, usd, _ in legs if is_paper(venue) == paper)


def unread(missing) -> dict[bool, frozenset]:
    """``{paper: classes}``: the classes whose paper (True) or demo (False) figure the venues in ``missing`` leave
    unknown (``book.missing``, a failed read, and ``book.pending``, no read yet: their legs are absent), from what each
    venue feeds (``FEEDS``; a venue not listed could feed any class)."""
    out: dict[bool, set] = {True: set(), False: set()}
    for venue in missing or ():
        out[is_paper(venue)].update(FEEDS.get(venue, (CRYPTO_CLASS, *ASSET_CLASSES, EVENTS_UNDERLYING)))
    return {k: frozenset(v) for k, v in out.items()}


def _lines(net: dict[str, list[tuple]], missing=()) -> list[dict]:
    """``book.exposure`` from ``netted``: the coins first, then the share asset classes, then Events, each group largest
    first. ``net_usd``, ``paper_usd`` and ``demo_usd`` sum the line's rounded legs, so they agree with the legs it lists
    and paper + demo = net to the cent. A side a venue in ``missing`` (failed or not read yet) may feed (``unread``) is
    None: that venue's legs are absent, so the sum of the rest is not the figure. ``net_usd`` stays the listed legs'
    sum, as before."""
    blind = unread(missing)
    out = []
    for u, legs in net.items():
        shown = [{'venue': v, 'alpha': a, 'instrument': i, 'usd': _round(usd), 'symbol': sym} for v, a, i, usd, sym in legs]
        cls = line_class(u)
        part = lambda paper: None if cls in blind[paper] else _round(_sum(l['usd'] for l in shown if is_paper(l['venue']) == paper))
        out.append({'underlying': u, 'asset_class': cls, 'net_usd': _round(_sum(l['usd'] for l in shown)),
                    'paper_usd': part(True), 'demo_usd': part(False), 'legs': shown})
    last = dict.fromkeys(ASSET_CLASSES, 1) | {EVENTS_UNDERLYING: 2}
    return sorted(out, key=lambda e: (last.get(e['underlying'], 0), -abs(e['net_usd'] or sum(abs(l['usd'] or 0) for l in e['legs']))))


def exposure(items: list[dict], hedge_rows: list | None, hedge_value: dict | None, prices: dict | None = None) -> list[dict]:
    """``book.exposure``: legs per underlying, netted (``netted``), each line with its paper and demo parts (``_lines``)."""
    return _lines(netted(items, hedge_rows, hedge_value, prices))


def _paper_gross(items: list[dict] | None) -> dict[str, float | None]:
    """Per class, the paper positions' absolute values summed: a position's owners' parts are added back together first
    (a position two sleeves share counts once), then a long and a short both add. None for a class with an unknown value."""
    positions: dict[tuple, float | None] = {}
    for i in items or []:
        if not isinstance(i, dict) or not is_paper(i.get('venue')) or not i.get('underlying'):
            continue
        key = (line_class(i['underlying']), i.get('venue'), i.get('symbol'))
        usd, before = _f(i.get('usd')), positions.get(key, 0.0)
        positions[key] = None if usd is None or before is None else before + usd
    gross: dict[str, float | None] = {}
    for (cls, _, _), usd in positions.items():
        before = gross.get(cls, 0.0)
        gross[cls] = None if usd is None or before is None else before + abs(usd)
    return {c: _round(g) for c, g in gross.items()}


def _roll(name: str, members: list[dict]) -> dict:
    """One ``book.classes`` child: its members' unrounded paper and demo sums, each rounded once."""
    return {'underlying': name, 'paper_usd': _round(_sum(m['paper'] for m in members)), 'demo_usd': _round(_sum(m['demo'] for m in members)),
            'lines_n': len(members), 'underlyings': [m['underlying'] for m in members]}


def classes(net: dict[str, list[tuple]], items: list[dict], missing=()) -> list[dict]:
    """``book.classes`` from ``netted``: the exposure lines rolled up per ``asset_class`` from their unrounded legs (so
    a class equals its positions' total to the cent), largest ``|paper_usd|`` first, then ``|demo_usd|``. Paper and demo
    stay apart; ``gross_usd`` is the paper gross of the positions in ``items`` (``_paper_gross``). A class that is one
    line (a share class, Events) has no children; Crypto's are its majors (``CRYPTO_MAJORS``) and, for two or more
    other coins, one ``ALTS`` child (a single other coin keeps its own name). A side a venue in ``missing`` (failed or not
    read yet) may feed (``unread``) is None on the class and its children, and so is the gross when it is the paper side."""
    blind = unread(missing)
    groups: dict[str, list[dict]] = {}
    for u, legs in net.items():
        cls = line_class(u)
        paper = None if cls in blind[True] else _money(legs, True)
        demo = None if cls in blind[False] else _money(legs, False)
        size = abs(paper) if paper is not None else sum(abs(usd or 0) for venue, _, _, usd, _ in legs if is_paper(venue))
        groups.setdefault(cls, []).append({'underlying': u, 'paper': paper, 'demo': demo, 'size': size})
    gross = _paper_gross(items) | dict.fromkeys(blind[True])
    out = []
    for cls, members in groups.items():
        members.sort(key=lambda m: (-m['size'], m['underlying']))
        alts = [m for m in members if cls == CRYPTO_CLASS and m['underlying'] not in CRYPTO_MAJORS]
        alts = alts if len(alts) >= 2 else []
        children = [] if len(members) == 1 and members[0]['underlying'] == cls else (
            [_roll(m['underlying'], [m]) for m in members if m not in alts] + ([_roll(ALTS, alts)] if alts else []))
        total = _roll(cls, members)
        size = abs(total['paper_usd']) if total['paper_usd'] is not None else sum(m['size'] for m in members)
        line = {'asset_class': cls, 'paper_usd': total['paper_usd'], 'demo_usd': total['demo_usd'], 'gross_usd': gross.get(cls, 0.0),
                'lines_n': len(members), 'children': children}
        out.append((-size, -abs(total['demo_usd'] or 0), cls, line))
    return [c for *_, c in sorted(out, key=lambda t: t[:3])]


def pending(snaps: dict | None, kalshi) -> list[str]:
    """``book.pending``: the venues with no read yet, so their legs are not in the netting either. An ``ACCOUNTS`` venue
    with no snapshot (``snapshots``: the hedge venue before the hedge job's first run, the venue_accounts job's venues
    before its first value, a failed first run included: it cannot tell a venue without keys from a failed one) and
    Kalshi before the Kalshi job's first run (``kalshi`` not a dict; a not-configured or failed Kalshi job is a dict
    with an error, so it is in ``book.missing``). A ``REFERENCE_ONLY`` venue is never pending: it has no legs to wait for."""
    out = sorted(venue for key, (venue, _, _) in ACCOUNTS.items() if venue not in REFERENCE_ONLY and not isinstance((snaps or {}).get(key), dict))
    if not isinstance(kalshi, dict):
        out.append('kalshi')
    return out


def book_view(items: list[dict], hedge: dict | None, hedge_value: dict | None, alpaca_positions, snaps: dict, kalshi) -> dict:
    """``book`` in /api/desk: ``exposure``, ``classes`` (its lines per asset class), ``demo_usd`` (every demo leg summed,
    the book's one demo figure) plus ``missing``, the accounts whose latest read failed, and ``pending``, the venues not
    read yet. Neither's legs are in the netting, so a net can be incomplete (the UI says so), and the paper
    or demo figures such a venue feeds are null (``unread``). ``demo_usd`` is null while any demo venue is missing or
    pending, even one with no line to carry it (a cold desk's is null, not a known 0). A ``REFERENCE_ONLY`` venue is
    never in ``missing``: it has no legs to miss (its failure stays on its account, ``accounts.<key>.error``)."""
    prices = {coin_of_alpaca(p.get('symbol')): _f(p.get('current_price')) for p in alpaca_positions or []
              if isinstance(p, dict) and p.get('asset_class') == 'crypto' and _f(p.get('current_price'))}
    missing = sorted(ACCOUNTS[k][0] for k, s in (snaps or {}).items() if k in ACCOUNTS and ACCOUNTS[k][0] not in REFERENCE_ONLY
                     and isinstance(s, dict) and s.get('error') and s.get('keys') is not False)
    if isinstance(kalshi, dict) and kalshi.get('error'):
        missing.append('kalshi')
    waiting = pending(snaps, kalshi)
    blind = missing + waiting  # every venue whose legs are absent: failed, or not read yet
    net = netted(items, (hedge or {}).get('coins'), hedge_value, prices)
    demo = None if unread(blind)[False] else _round(_sum(_money(legs, False) for legs in net.values()))
    return {'exposure': _lines(net, blind), 'classes': classes(net, items, blind), 'demo_usd': demo, 'missing': missing, 'pending': waiting}

"""The Kalshi maker premium with a recorded queue position, forward (QUEUE row 96, #3499; this module #3573).

    python -m lab.research.studies.kalshi_maker_queue_forward --status        # counts so far (no fill, outcome or P&L)
    python -m lab.research.studies.kalshi_maker_queue_forward --feasibility --from D --to D  # Frozen (b), pre-window only
    python -m lab.research.studies.kalshi_maker_queue_forward --look          # the one look, on or after fixed.look_after

Experiment ``lab/experiments/kalshi-maker-queue-forward.toml``: its notes fix the rule, the queue model, the fees, the
window and the bar; its readings block of 2026-11-24 (#3573) fixes what the notes leave open, and every constant here is
read from its ``[fixed]`` table. No account, key or order: the desk's recorded public books
(``lab/marketdata/kalshi_books.py``, read through its own readers) and Kalshi's public tape, results and listing,
fetched at the look. This module holds no rule parameter that is not in the toml.

The three points of the study PR's research review, as implemented:

1. A successful poll cycle is computed here from the sweep line's own counts, ``polled / universe >=
   fixed.min_cycle_market_share`` (0.99) with no disk-floor reason, never from the recorder's ``beat``/``miss`` event,
   which marks its own 0.95 (``kalshi_books.OK_SHARE``). A ``beat`` that read 96% of its universe is not a successful
   cycle here; an hour is covered with ``fixed.min_polls_per_hour`` (54) successful cycles, a cycle belonging to the UTC
   hour of its line's ``t`` (its end, as the recorder's own beats per hour).
2. "The UTC date of the market's result" is the UTC date of the market's ``settlement_ts`` as Kalshi's market object
   reports it at the look (``/markets/{ticker}``, else ``/historical/markets/{ticker}``): the time Kalshi settled the
   market and posted its result. It is the field that says when the result existed, so the same field decides whether
   a result is in by ``fixed.results_as_of`` (``settlement_ts`` before 2027-03-22 00:00 UTC); ``close_time`` and the
   expiration times are when trading stops or is scheduled to, not when the result is known. A market with no
   ``settlement_ts`` has no result as of the look (unsettled), whatever its ``result`` field says.
3. Frozen (b): the horizon gap is counted on the open Economics and Financials markets in the public listing (all open
   markets, ``/markets?status=open``, whose series' ``/series`` category is one of the two), never on the recorder's
   candidates, which are listed by close window and so cannot hold a market whose ``close_time`` is beyond 7 days
   (``horizon_gap``). The universe check likewise reads the public listing and tape, never the recorder's list.

Clock and look-ahead: a decision at a market's poll t0 reads the books and sweeps up to t0 and the tape before t0 (the
24-hour volume); a quote's state at a later decision reads only that market's polls and tape up to it. The next poll t1
(within ``fixed.max_t1_gap_seconds``) and the later polls only set and cap the queue ahead of a placed quote, as the
toml allows; they never choose which quotes are placed (every decision time after t0 is itself a successful poll at or
after t1, so the quote's queue is known by then). Times are UTC epoch ms; prices integer units of $0.0001 rounded to
the market's tick.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from lab.marketdata import kalshi_books as kb
from lab.paths import REPO
from lab.predmarkets import kalshi
from lab.research import registry

EXPERIMENT = 'kalshi-maker-queue-forward'
STUDY = 'kalshi_maker_queue_forward'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
MODULE_PATH = 'lab/research/studies/kalshi_maker_queue_forward.py'
RECORDER_PATH = 'lab/marketdata/kalshi_books.py'
TOML_PATH = f'lab/experiments/{EXPERIMENT}.toml'

U = 10_000                       # price units per dollar: Kalshi's dollar strings carry 4 decimals
HOUR_MS, DAY_MS = 3_600_000, 86_400_000
CATEGORIES = tuple(FIX['categories'])
HORIZON_CATEGORIES = ('Economics', 'Financials')  # Mentions: fixed.mentions_horizon = none
EXCLUDED_PREFIX = 'KXMVE'
FED_SERIES = 'KXFEDDECISION'     # "Fed decision series alone", a diagnostic the toml names
MIN_BID, MAX_BID = round(FIX['min_favourite_bid'] * U), round(FIX['max_favourite_bid'] * U)
HORIZON_MS = FIX['max_days_to_expiry'] * DAY_MS
MIN_VOLUME = FIX['min_volume_24h']
QUOTE = FIX['quote_contracts']
MAX_HELD = FIX['max_contracts_per_market']
LIFE_MS = FIX['quote_lifetime_hours'] * HOUR_MS
BUFFER_MS = FIX['clock_buffer_seconds'] * 1000
T1_GAP_MS = FIX['max_t1_gap_seconds'] * 1000
FEE_TYPE = 'quadratic_with_maker_fees'  # fixed.maker_fee: charged on every series
FEE_FLOOR = 0.0175               # fixed.maker_fee's 0.0175 x m x C x b(1-b): a lower published rate never applies
HAIRCUT_DIAG = 0.01              # row 19's fixed 1c haircut, the diagnostic the toml names
INF = math.inf
EPS = 1e-9
VARIANTS = ('queue', 'front', 'pro_rata')  # the verdict's model; front of the queue and pro-rata are diagnostics
DISK_FLOOR = 'disk floor'        # the recorder's reason text when it wrote no book (kalshi_books.Recorder.sweep)


def _day_ms(d: str) -> int:
    x = date.fromisoformat(d)
    return int(datetime(x.year, x.month, x.day, tzinfo=timezone.utc).timestamp() * 1000)


def _ms(text) -> int | None:
    """An ISO time (``Z`` or offset) or epoch seconds as epoch ms; None when missing or unparseable."""
    if text in (None, ''):
        return None
    if isinstance(text, (int, float)):
        return int(text * 1000)
    try:
        return int(datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp() * 1000)
    except ValueError:
        return None


def _utc_day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


WINDOW = (_day_ms(EXP.holdout[0]), _day_ms(EXP.holdout[1]) + DAY_MS)  # placement times, [start, end)
AS_OF = _day_ms(FIX['results_as_of'])
LOOK_AFTER = date.fromisoformat(FIX['look_after'])
MUST_LOOK_BY = date.fromisoformat(FIX['must_look_by'])


# ---------------------------------------------------------------- prices and books

def tick(structure: str, p: int) -> int:
    """The market's tick in units at price ``p`` (``price_level_structure`` as recorded at first sight): 1c for
    ``linear_cent``, 0.1c for ``deci_cent``, 0.1c below 10c and above 90c and 1c between for ``tapered_deci_cent``;
    any other structure is compared at Kalshi's 4-decimal precision."""
    if structure == 'linear_cent':
        return 100
    if structure == 'deci_cent':
        return 10
    if structure == 'tapered_deci_cent':
        return 10 if p < 1000 or p > 9000 else 100
    return 1


def units(x, structure: str) -> int:
    """A dollar price (string or number) in units, rounded to the nearest tick: never compared as floats."""
    p = round(float(x) * U)
    t = tick(structure, p)
    return round(p / t) * t


def ladder(levels, structure: str) -> list[tuple[int, float]]:
    """A recorded side (``[[price, size], ...]`` strings, best price last) as ``[(units, size)]``."""
    return [(units(p, structure), float(s)) for p, s in levels or []]


def size_at(lad: list[tuple[int, float]], b: int) -> float | None:
    """S: the displayed size at ``b`` on a bid ladder; 0 when ``b`` is inside the recorded range and absent; None when
    ``b`` is beyond the recorded depth (the side holds ``kalshi_books.DEPTH`` levels and ``b`` is below the worst)."""
    hit = [s for p, s in lad if p == b]
    if hit:
        return float(sum(hit))
    if len(lad) >= kb.DEPTH and b < min(p for p, _ in lad):
        return None
    return 0.0


def favourite(yes: list, no: list) -> tuple[str, int] | None:
    """``(side, b)``: the one side whose best bid is in [min_favourite_bid, max_favourite_bid]; None if neither or
    both (both cannot happen on an uncrossed book)."""
    hits = [(side, lad[-1][0]) for side, lad in (('yes', yes), ('no', no)) if lad and MIN_BID <= lad[-1][0] <= MAX_BID]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- market metadata, as first seen

@dataclass(frozen=True)
class Meta:
    ticker: str
    event: str
    series: str
    category: str
    close_ms: int | None
    eet_ms: int | None
    structure: str
    fee_multiplier: float


def meta_of(rec: dict) -> Meta:
    """A ``first_seen`` line as ``Meta``; a missing or unreadable fee multiplier is 1 (the fee uses max(m, 1))."""
    try:
        fm = float(rec.get('fee_multiplier'))
    except (TypeError, ValueError):
        fm = 1.0
    return Meta(rec.get('ticker') or '', rec.get('event_ticker') or '', rec.get('series') or '',
                rec.get('category') or '', _ms(rec.get('close_time')), _ms(rec.get('expected_expiration_time')),
                rec.get('price_level_structure') or '', fm)


# ---------------------------------------------------------------- the tape

class Tape:
    """One market's public prints (``ms``, ``yes`` dollars, ``count``, ``taker`` side or None, ``block``: Kalshi's
    ``is_block_trade``), oldest first, in the order Kalshi printed them at a shared time; prices rounded to the
    market's tick. A block trade is off the book: it counts toward the 24-hour volume only."""

    def __init__(self, rows: list[dict], structure: str = ''):
        rows = sorted(rows, key=lambda r: r['ms'])  # stable: ties keep the fetched order
        self.ms = [int(r['ms']) for r in rows]
        self.yes = [units(r['yes'], structure) for r in rows]
        self.count = [float(r['count']) for r in rows]
        self.taker = [r.get('taker') for r in rows]
        self.block = [bool(r.get('block')) for r in rows]
        self.cum = [0.0]
        for c in self.count:
            self.cum.append(self.cum[-1] + c)

    def __len__(self) -> int:
        return len(self.ms)

    def volume(self, lo: int, hi: int) -> float:
        """Contracts printed in [lo, hi), whatever the taker side (including none)."""
        return self.cum[bisect.bisect_left(self.ms, hi)] - self.cum[bisect.bisect_left(self.ms, lo)]

    def fav(self, i: int, side: str) -> int:
        """Row ``i``'s price on ``side``."""
        return self.yes[i] if side == 'yes' else U - self.yes[i]

    def at_volume(self, side: str, b: int, lo: int, hi: int) -> float:
        """V(lo, hi]: contracts printed at ``b`` on ``side`` by a taker of the other side (who bought at 1 - b)."""
        longshot = 'no' if side == 'yes' else 'yes'
        i, j = bisect.bisect_right(self.ms, lo), bisect.bisect_right(self.ms, hi)
        return sum(self.count[k] for k in range(i, j)
                   if self.taker[k] == longshot and not self.block[k] and self.fav(k, side) == b)


# ---------------------------------------------------------------- the recording

class Recording:
    """The recorder's files under ``root``, streamed in time order (the window holds far more polls than memory):
    ``sweeps`` (every sweep line), ``polls`` (each market's successful polls with its book), plus the relist universes,
    the failed tickers, the ``series`` lines and the ``first_seen`` metadata, read once."""

    def __init__(self, root: Path, last_ms: int | None = None):
        self.root = Path(root)
        on_disk = sorted({p.name.split('.')[0] for name in kb.FOLDERS if (self.root / name).is_dir()
                          for p in (self.root / name).iterdir() if re.match(r'\d{4}-\d{2}-\d{2}\.ndjson', p.name)})
        last = _utc_day(tape_span()[1] if last_ms is None else last_ms)  # through the last poll a quote can use
        self.days = [d for d in on_disk if d <= last]
        self.kept: dict[int, tuple[str, ...]] = {}
        self.series_lines: list[tuple[int, dict]] = []
        for r in kb._records(self.root / 'universe', self.days):  # one line at a time: relist lines hold ~9,000 candidates
            if r.get('event') == 'relist' and isinstance(r.get('kept'), list):
                self.kept[r['t']] = tuple(sys.intern(k) for k in r['kept'] if isinstance(k, str))
            elif r.get('event') == 'series' and isinstance(r.get('series'), dict):
                self.series_lines.append((r['t'], r['series']))
        self.series_lines.sort(key=lambda x: x[0])
        self.fails = kb.read_fails(self.root, self.days[0], self.days[-1]) if self.days else {}
        self.meta = {k: meta_of(v) for k, v in (kb.read_first_seen(self.root, self.days[0], self.days[-1])
                                                if self.days else {}).items() if isinstance(k, str)}

    def sweeps(self) -> Iterator[dict]:
        """Every sweep line (``beat`` or ``miss`` with ``batches``), in write order (by its end ``t``)."""
        for r in kb._records(self.root / 'beats', self.days):
            if r.get('event') in ('beat', 'miss') and isinstance(r.get('batches'), list):
                yield r

    def failed(self, s: dict) -> set[str] | None:
        """Every ticker the sweep failed; None when the full list is not on disk (its polls then count as failed)."""
        n = s.get('failed') or 0
        if n == 0:
            return set()
        if s['t'] in self.fails:
            return set(self.fails[s['t']])
        named = s.get('failed_tickers') or []
        return set(named) if len(named) >= n else None

    def polls(self) -> Iterator[tuple[str, int, int, tuple]]:
        """``(ticker, sent ms, received ms, (yes, no))`` for each successful poll of a market, in time order. A poll is
        successful when its batch is ok, the market is not among the sweep's failed tickers, the sweep line carries no
        disk-floor reason, the batch maps to its relist line's ``kept`` list, and a book of the market has been read
        (its row of this sweep, or its last row before: the recorder writes a book only when it changed)."""
        rows = kb.read_books(self.root, self.days[0], self.days[-1]) if self.days else iter(())
        pending = next(rows, None)
        latest: dict[str, tuple] = {}
        for s in self.sweeps():
            while pending is not None and pending['t'] <= s['t']:
                if isinstance(pending.get('k'), str):
                    latest[pending['k']] = (pending.get('yes') or [], pending.get('no') or [])
                pending = next(rows, None)
            if DISK_FLOOR in str(s.get('reason') or ''):
                continue
            kept = self.kept.get(s.get('relist_t'))
            failed = self.failed(s)
            if kept is None or len(kept) != s.get('universe') or failed is None:
                continue
            for batch in s['batches']:
                if not (isinstance(batch, list) and len(batch) == 5 and batch[2] == 1):
                    continue
                sent, got, _, lo, hi = batch
                for k in kept[lo:hi]:
                    if k not in failed and k in latest:
                        yield k, sent, got, latest[k]

    def category_at(self, series: str, event: str, at_ms: int) -> str | None:
        """The ``/series`` category of an event's series in the last ``series`` line written at or before ``at_ms``."""
        i = bisect.bisect_right([t for t, _ in self.series_lines], at_ms) - 1
        if i < 0:
            return None
        cats = self.series_lines[i][1]
        name = series or kb.series_of(event, cats) or ''
        entry = cats.get(name)
        return entry[0] if isinstance(entry, list) and entry else None


def successful_cycle(s: dict) -> bool:
    """Review point 1: ``polled / universe >= fixed.min_cycle_market_share`` and no disk-floor reason; the line's
    ``event`` (the recorder's 0.95 beat) is not read."""
    u, p = s.get('universe'), s.get('polled')
    if not isinstance(u, int) or not isinstance(p, int) or u <= 0:
        return False
    return p >= FIX['min_cycle_market_share'] * u and DISK_FLOOR not in str(s.get('reason') or '')


def cycles(rec: Recording) -> dict:
    """``{hour start ms: successful cycles}``, by the hour of each sweep line's end ``t``."""
    out: dict[int, int] = {}
    for s in rec.sweeps():
        if successful_cycle(s):
            h = s['t'] // HOUR_MS * HOUR_MS
            out[h] = out.get(h, 0) + 1
    return out


def covered_hours(per_hour: dict[int, int]) -> set[int]:
    return {h for h, n in per_hour.items() if n >= FIX['min_polls_per_hour']}


def window_hours(lo: int | None = None, hi: int | None = None) -> list[int]:
    return list(range(WINDOW[0] if lo is None else lo, WINDOW[1] if hi is None else hi, HOUR_MS))


def tape_span() -> tuple[int, int]:
    """The tape read at the look: from 24 hours before the window (the first decision's volume) to the last poll."""
    return WINDOW[0] - DAY_MS, WINDOW[1] + LIFE_MS + T1_GAP_MS


# ---------------------------------------------------------------- eligibility

def book_eligible(meta: Meta | None, book: tuple, t0: int, window: tuple[int, int] | None = None) -> tuple[str, int] | None:
    """Every condition of a decision at ``t0`` but the tape's 24-hour volume: in the window, a recorded market of the
    three categories (not KXMVE), before its recorded close, within 7 days of its recorded expected expiry
    (Economics and Financials), and one favourite side with its best bid in range. Returns ``(side, b)``."""
    window = window or WINDOW
    if meta is None or not (window[0] <= t0 < window[1]) or meta.category not in CATEGORIES:
        return None
    if meta.ticker.startswith(EXCLUDED_PREFIX) or (meta.close_ms is not None and t0 >= meta.close_ms):
        return None
    if meta.category in HORIZON_CATEGORIES and (meta.eet_ms is None or not 0 < meta.eet_ms - t0 <= HORIZON_MS):
        return None
    return favourite(ladder(book[0], meta.structure), ladder(book[1], meta.structure))


def volume_ok(tape: Tape | None, t0: int) -> bool:
    return tape is not None and tape.volume(t0 - DAY_MS, t0) >= MIN_VOLUME


# ---------------------------------------------------------------- the queue model

@dataclass
class Quote:
    ticker: str
    side: str
    b: int
    t0: int
    cancel: int
    s0: float
    mode: str
    pos: int = 0                     # next tape row to read
    ahead: float | None = None       # None until t1 (or its deadline) is known
    t1: int | None = None
    filled: float = 0.0
    fills: list = field(default_factory=list)   # (ms, contracts, 'at' | 'through')
    done_at: int | None = None       # the time it filled in full
    last_s: float | None = None      # pro_rata: S at the last poll read
    last_t: int | None = None

    @property
    def left(self) -> float:
        return QUOTE - self.filled

    def ended(self, t: int) -> bool:
        return (self.done_at is not None and self.done_at <= t) or self.cancel <= t


def set_ahead(q: Quote, tape: Tape, t1: int | None, s1: float | None) -> None:
    """The size ahead at placement: S(t0) + max(0, S(t1) - S(t0) + V(t0, t1]); unbounded when t1 is missing or late
    (``t1 is None``) or ``b`` is beyond the recorded depth at t1 (``s1 is None``). Front of the queue: 0."""
    if q.mode == 'front':
        q.ahead = 0.0
    elif t1 is None or s1 is None:
        q.ahead = INF
    else:
        q.ahead = q.s0 + max(0.0, s1 - q.s0 + tape.at_volume(q.side, q.b, q.t0, t1))
    q.t1, q.last_s, q.last_t = t1, s1, t1


def advance(q: Quote, tape: Tape, upto: int) -> None:
    """Read the tape rows after t0 + clock buffer, before the cancel and at or before ``upto``, in print order: a row
    at ``b`` whose taker bought the longshot reduces ``ahead`` first and fills the rest at ``b``; any row whose price
    on our side is below ``b`` fills everything left at ``b`` (a through-trade); a row at ``b`` whose taker bought our
    side fills everything left at ``b`` (a crossing: that taker's order would have hit our bid first, amended
    2026-11-24). A block trade does nothing. One fill per row."""
    longshot = 'no' if q.side == 'yes' else 'yes'
    n = len(tape)
    while q.done_at is None and q.pos < n and tape.ms[q.pos] <= upto:
        i = q.pos
        q.pos += 1
        ms = tape.ms[i]
        if ms >= q.cancel:
            q.pos = n
            break
        if tape.block[i]:
            continue
        f = tape.fav(i, q.side)
        take, kind = 0.0, ''
        if f < q.b:
            take, kind = q.left, 'through'
        elif f == q.b and tape.taker[i] == q.side:
            take, kind = q.left, 'cross'
        elif f == q.b and tape.taker[i] == longshot and q.ahead != INF:
            used = min(q.ahead, tape.count[i])
            q.ahead -= used
            take, kind = min(tape.count[i] - used, q.left), 'at'
        if take > EPS:
            q.filled += take
            q.fills.append((ms, take, kind))
            if q.left <= EPS:
                q.done_at = ms


def cross(q: Quote, other: list[tuple[int, float]], t: int) -> None:
    """A successful poll at ``t`` (after t0 + clock buffer, before the cancel) whose other side's best bid is at or
    above 1 - b: an ask rests at or below our bid, which it would have hit first, so everything left fills at ``b``
    at ``t`` whatever the queue (amended 2026-11-24)."""
    if q.done_at is None and q.t0 + BUFFER_MS < t < q.cancel and other and other[-1][0] >= U - q.b:
        q.fills.append((t, q.left, 'cross'))
        q.filled = float(QUOTE)
        q.done_at = t


def cap(q: Quote, tape: Tape, t: int, s: float | None) -> None:
    """A later poll at ``t``: the orders counted ahead must still rest at ``b``, so ahead = min(ahead, S(t)); no cap
    when ``b`` is beyond the recorded depth (``s is None``) or the queue is unbounded. ``pro_rata`` (a diagnostic)
    first spreads the level's net cancellations since the last poll read over the whole queue."""
    if q.ahead is None or q.ahead == INF or s is None:
        return
    if q.mode == 'pro_rata' and q.last_s is not None and q.last_t is not None:
        base = q.last_s - tape.at_volume(q.side, q.b, q.last_t, t)
        if base > EPS and s < base:
            q.ahead *= s / base
    q.ahead = min(q.ahead, s)
    q.last_s, q.last_t = s, t


@dataclass
class MarketState:
    quote: Quote | None = None
    held: float = 0.0
    done: list = field(default_factory=list)


class Simulator:
    """One variant of the rule over the stream of polls: ``on_poll`` per successful poll, ``finish`` at the end."""

    def __init__(self, mode: str, tapes: dict[str, Tape], meta: dict[str, Meta]):
        self.mode, self.tapes, self.meta = mode, tapes, meta
        self.state: dict[str, MarketState] = {}

    def _close(self, st: MarketState) -> None:
        st.held += st.quote.filled
        st.done.append(st.quote)
        st.quote = None

    def on_poll(self, k: str, t: int, book: tuple, decision: tuple[str, int] | None) -> bool:
        """A successful poll of ``k`` received at ``t``; ``decision`` is ``(side, b)`` when ``t`` is a decision time at
        which the market is eligible. Returns True when a quote is placed."""
        st = self.state.setdefault(k, MarketState())
        q, tape = st.quote, self.tapes.get(k)
        if q is not None:
            meta = self.meta[k]
            if q.ahead is None:  # this is the next successful poll after t0: t1, unless it came too late
                if t - q.t0 <= T1_GAP_MS:
                    side = ladder(book[0] if q.side == 'yes' else book[1], meta.structure)
                    set_ahead(q, tape, t, size_at(side, q.b))
                else:
                    set_ahead(q, tape, None, None)
                is_t1 = True
            else:
                is_t1 = False
            advance(q, tape, t)
            cross(q, ladder(book[1] if q.side == 'yes' else book[0], meta.structure), t)
            if q.ended(t):
                self._close(st)
            elif not is_t1:  # a later poll: the rows it may already show first (skew against us), then the cap
                advance(q, tape, t + BUFFER_MS)
                side = ladder(book[0] if q.side == 'yes' else book[1], meta.structure)
                cap(q, tape, t, size_at(side, q.b))
        if decision is None or st.quote is not None or st.held + QUOTE > MAX_HELD + EPS:
            return False
        side, b = decision
        meta = self.meta[k]
        lad = ladder(book[0] if side == 'yes' else book[1], meta.structure)
        cancel = t + LIFE_MS if meta.close_ms is None else min(t + LIFE_MS, meta.close_ms)
        st.quote = Quote(k, side, b, t, cancel, size_at(lad, b) or 0.0, self.mode,
                         pos=bisect.bisect_right(tape.ms, t + BUFFER_MS))
        return True

    def finish(self) -> list[Quote]:
        """Close every live quote at its cancel (no t1 seen: unbounded) and return every quote, oldest first."""
        for k, st in self.state.items():
            if st.quote is not None:
                if st.quote.ahead is None:
                    set_ahead(st.quote, self.tapes[k], None, None)
                advance(st.quote, self.tapes[k], st.quote.cancel)
                self._close(st)
        return sorted((q for st in self.state.values() for q in st.done), key=lambda q: (q.t0, q.ticker))


def decision_stream(rec: Recording, covered: set[int]) -> Iterator[tuple[str, int, tuple, bool]]:
    """``(ticker, received ms, book, is decision time)`` for every successful poll: a decision time is a market's
    first successful poll received in a covered UTC hour."""
    last: dict[str, int] = {}
    for k, _, got, book in rec.polls():
        h = got // HOUR_MS * HOUR_MS
        first = h in covered and last.get(k) != h
        if first:
            last[k] = h
        yield k, got, book, first


def scan(rec: Recording, covered: set[int], window: tuple[int, int] | None = None) -> dict:
    """Pass 1, no tape: each market's hours with a decision time (the universe check) and the markets with a decision
    time that meets every condition but the 24-hour volume (whose tape the look fetches)."""
    window = window or WINDOW
    hours: dict[str, set[int]] = {}
    candidates: set[str] = set()
    polls = decisions = 0
    for k, t, book, first in decision_stream(rec, covered):
        polls += 1
        if not first or not (window[0] <= t < window[1]):
            continue
        decisions += 1
        hours.setdefault(k, set()).add(t // HOUR_MS * HOUR_MS)
        if book_eligible(rec.meta.get(k), book, t, window) is not None:
            candidates.add(k)
    return {'hours': hours, 'candidates': candidates, 'polls': polls, 'decision_times': decisions}


def simulate(rec: Recording, covered: set[int], tapes: dict[str, Tape], modes=VARIANTS,
             window: tuple[int, int] | None = None) -> dict[str, list[Quote]]:
    """Pass 2: every variant over the same stream. Eligibility (book and the tape's volume before t0) is decided once
    per decision time, before any variant's state is read, so it is the same for all."""
    sims = {m: Simulator(m, tapes, rec.meta) for m in modes}
    for k, t, book, first in decision_stream(rec, covered):
        if k not in tapes and not any(k in s.state for s in sims.values()):
            continue
        decision = None
        if first:
            fav = book_eligible(rec.meta.get(k), book, t, window)
            if fav is not None and volume_ok(tapes.get(k), t):
                decision = fav
        for s in sims.values():
            if decision is not None or k in s.state:
                s.on_poll(k, t, book, decision)
    return {m: s.finish() for m, s in sims.items()}


# ---------------------------------------------------------------- outcomes, P&L, capital

def outcome(o: dict | None) -> tuple[str, int | None]:
    """``('yes' | 'no' | 'other' | 'unsettled', settlement ms)`` as of ``fixed.results_as_of`` from the market object:
    a result is in only with a ``settlement_ts`` before it (review point 2)."""
    if not o:
        return 'unsettled', None
    at = _ms(o.get('settlement_ts'))
    if at is None or at >= AS_OF:
        return 'unsettled', None
    r = o.get('result')
    return (r if r in ('yes', 'no') else 'other'), at


def maker_fee(b: float, contracts: float, multiplier: float) -> float:
    """The desk's maker fee (``kalshi.maker_fee``, every series charged) at max(multiplier, 1) and a rate of at least
    ``FEE_FLOOR``: ceil_4dp(rate x m x C x b(1-b))."""
    rate = max(kalshi.MAKER_RATE, FEE_FLOOR)
    return kalshi.maker_fee(b, contracts, max(multiplier, 1.0) * rate / kalshi.MAKER_RATE, FEE_TYPE)


def fill_rows(quotes: list[Quote], meta: dict[str, Meta], outcomes: dict[str, dict], haircut: float = 0.0,
              fees: bool = True) -> list[dict]:
    """One row per simulated fill: contracts, net per contract in dollars and its clusters. Fee per fill from the
    desk's helper at max(recorded fee_multiplier, 1), on every series."""
    out = []
    for q in quotes:
        m = meta[q.ticker]
        res, at = outcome(outcomes.get(q.ticker))
        for ms, c, kind in q.fills:
            fee = maker_fee(q.b / U, c, m.fee_multiplier) if fees else 0.0
            if res in ('yes', 'no'):
                gross = (1.0 if res == q.side else 0.0) - q.b / U - haircut
            else:
                gross = 0.0  # settled other than yes or no: the stake comes back; unsettled: left out
            out.append({'ticker': q.ticker, 'event': m.event, 'series': m.series, 'category': m.category,
                        'side': q.side, 'b': q.b / U, 'ms': ms, 'contracts': c, 'kind': kind, 'fee': fee,
                        'net': gross - fee / c, 'result': res, 'settled_ms': at, 'date': _utc_day(ms),
                        'result_date': _utc_day(at) if at is not None else None, 't0': q.t0,
                        'hours_to_expiry': None if m.eet_ms is None else (m.eet_ms - ms) / HOUR_MS})
    return out


def _num(x):
    return None if x is None or not math.isfinite(x) else x


def cluster_t(x: list[float], w: list[float], groups: list) -> float:
    """t of the contract-weighted mean, cluster-robust (CR1): se^2 = G/(G-1) sum_g (sum_i w_i (x_i - m))^2 / W^2."""
    W = sum(w)
    if W <= 0:
        return float('nan')
    m = sum(a * b for a, b in zip(x, w)) / W
    sums: dict = {}
    for a, b, g in zip(x, w, groups):
        sums[g] = sums.get(g, 0.0) + b * (a - m)
    G = len(sums)
    if G < 2:
        return float('nan')
    se = math.sqrt(G / (G - 1) * sum(v * v for v in sums.values())) / W
    return m / se if se > 0 else float('nan')


def capital(quotes: list[Quote], rows: list[dict], window_start: int | None = None) -> dict:
    """Committed capital as Kalshi collateralises it: a resting quote locks b x its unfilled contracts from placement to
    each fill and to its cancel or full fill; a scored fill locks b x contracts + fee from the fill to settlement.
    Mean = the time integral / the UTC days from the window start's day to the last day any capital is locked."""
    window_start = WINDOW[0] if window_start is None else window_start
    integral, last = 0.0, window_start
    for q in quotes:
        t, left = q.t0, float(QUOTE)
        end = q.done_at if q.done_at is not None else q.cancel
        for ms, c, _ in q.fills:
            integral += q.b / U * left * (ms - t)
            t, left = ms, left - c
        integral += q.b / U * max(left, 0.0) * (max(end, t) - t)
        last = max(last, end)
    for r in rows:
        if r['settled_ms'] is not None:
            integral += (r['b'] * r['contracts'] + r['fee']) * max(r['settled_ms'] - r['ms'], 0)
            last = max(last, r['settled_ms'])
    days = (date.fromisoformat(_utc_day(last)) - date.fromisoformat(_utc_day(window_start))).days + 1
    return {'days': days, 'mean_capital': integral / (days * DAY_MS)}


def stats(rows: list[dict], quotes: list[Quote]) -> dict:
    """The bar's statistics on the scored fills (a yes, no or other result in by ``results_as_of``)."""
    s = [r for r in rows if r['result'] != 'unsettled']
    x, w = [r['net'] for r in s], [r['contracts'] for r in s]
    W = sum(w)
    pnl = sum(a * b for a, b in zip(x, w))
    by_event: dict[str, float] = {}
    for r in s:
        by_event[r['event']] = by_event.get(r['event'], 0.0) + r['net'] * r['contracts']
    top = max(by_event, key=lambda e: by_event[e]) if by_event else None
    rest = [r for r in s if r['event'] != top]
    w_rest = sum(r['contracts'] for r in rest)
    cap_ = capital(quotes, s)
    roc = None
    if cap_['mean_capital'] > 0:
        roc = pnl / cap_['mean_capital'] * 365 / cap_['days']
    return {'fills': len(s), 'contracts': W, 'events': len({r['event'] for r in s}),
            'dates': len({r['date'] for r in s}), 'net_per_contract': pnl / W if W else None,
            'net_cents': round(100 * pnl / W, 4) if W else None, 'pnl': pnl,
            't_event': _num(cluster_t(x, w, [r['event'] for r in s])), 't_date': _num(cluster_t(x, w, [r['date'] for r in s])),
            't_result_date': _num(cluster_t(x, w, [r['result_date'] for r in s])), 'top_event': top,
            'net_without_top_event': (sum(r['net'] * r['contracts'] for r in rest) / w_rest) if w_rest else None,
            'mean_capital': cap_['mean_capital'], 'days': cap_['days'], 'roc': roc,
            'through_share': (sum(r['contracts'] for r in s if r['kind'] in ('through', 'cross')) / W) if W else None}


def coverage_bar(cov: dict) -> list[str]:
    """Bar (1): every share at its floor, else the reasons (FAIL as untestable)."""
    out = []
    if (cov.get('hour_share') or 0) < FIX['min_coverage']:
        out.append(f"covered hours {cov.get('hour_share')} < {FIX['min_coverage']}")
    if (cov.get('universe_share') or 0) < FIX['min_universe_share']:
        out.append(f"universe check {cov.get('universe_share')} < {FIX['min_universe_share']}")
    if (cov.get('tape_share') or 0) < FIX['min_tape_share']:
        out.append(f"tape fetched for {cov.get('tape_share')} < {FIX['min_tape_share']} of the markets it decides")
    if cov.get('unsettled_share') is None or cov['unsettled_share'] > FIX['max_unsettled_share']:
        out.append(f"unsettled {cov.get('unsettled_share')} > {FIX['max_unsettled_share']} of filled contracts")
    return out


def bars(st: dict, cash: float | None) -> list[str]:
    """Bars (2)-(6) on the verdict's statistics; the reasons any fails (empty: all pass)."""
    out, t = [], FIX['holdout_t']
    if st['events'] < FIX['min_events'] or st['dates'] < FIX['min_dates']:
        out.append(f"{st['events']} events and {st['dates']} dates (needs {FIX['min_events']} and {FIX['min_dates']})")
    if not (st['net_per_contract'] or 0) > 0:
        out.append(f"net {st['net_cents']}c per filled contract is not > 0")
    for key in ('t_event', 't_date', 't_result_date'):
        v = st.get(key)
        if v is None or v < t:
            out.append(f'{key} {v} < {t}')
    if not (st['net_without_top_event'] or 0) > 0:
        out.append(f"net without the top event {st['net_without_top_event']} is not > 0")
    hurdle = None if cash is None else cash + FIX['min_excess_over_cash']
    if hurdle is None or st['roc'] is None or st['roc'] < hurdle:
        out.append(f"return on committed capital {st['roc']} < T-bill + {FIX['min_excess_over_cash']} ({hurdle})")
    return out


# ---------------------------------------------------------------- the universe check (Coverage) and Frozen (b)

def sampled(ticker: str) -> bool:
    return int(hashlib.sha256(ticker.encode('utf-8')).hexdigest(), 16) % FIX['universe_sample_mod'] == 0


def listed_volume(m: dict) -> float:
    for key in ('volume_fp', 'volume'):
        try:
            return float(m[key])
        except (KeyError, TypeError, ValueError):
            continue
    return 0.0


def universe_sample(listing: list[dict], settle_by: int | None = None) -> list[dict]:
    """The listed markets that settled by ``settle_by`` with lifetime volume >= min_volume_24h (not KXMVE), kept by
    the fixed hash: int(sha256(ticker).hexdigest(), 16) mod universe_sample_mod == 0. Category comes later (it needs
    the market's first print)."""
    settle_by = WINDOW[1] + 7 * DAY_MS if settle_by is None else settle_by
    seen, out = set(), []
    for m in listing:
        t = m.get('ticker')
        at = _ms(m.get('settlement_ts'))
        if (not isinstance(t, str) or t in seen or t.startswith(EXCLUDED_PREFIX) or at is None or at >= settle_by
                or listed_volume(m) < MIN_VOLUME or not sampled(t)):
            continue
        seen.add(t)
        out.append(m)
    return out


def universe_check(sample: list[dict], tapes: dict[str, Tape | None], rec: Recording, covered: set[int],
                   decision_hours: dict[str, set[int]], window: tuple[int, int] | None = None) -> dict:
    """Per sampled market (category: the last ``series`` line at or before its first print in the window), every
    covered hour H of the window at which the universe rule holds at H:00:00 (listed open <= H < listed close, the
    tape's 24-hour volume >= min_volume_24h, and for Economics and Financials 0 < listed expected expiry - H <= 7
    days); the share of those pairs with a decision time of that market in H. Counts only."""
    window = window or WINDOW
    pairs = recorded = 0
    by_cat: dict[str, list[int]] = {}
    missed_first = missed_later = 0
    events: dict[str, bool] = {}
    no_category = no_tape = 0
    for m in sample:
        k, tape = m['ticker'], tapes.get(m['ticker'])
        if tape is None:
            no_tape += 1
            continue
        i = bisect.bisect_left(tape.ms, window[0])
        if i >= len(tape) or tape.ms[i] >= window[1]:
            continue  # no print in the window: no hour meets the volume rule
        cat = rec.category_at(m.get('series_ticker') or '', m.get('event_ticker') or '', tape.ms[i])
        if cat not in CATEGORIES:
            no_category += cat is None
            continue
        open_ms, close_ms, eet = _ms(m.get('open_time')), _ms(m.get('close_time')), _ms(m.get('expected_expiration_time'))
        hours = [h for h in window_hours(*window)
                 if (open_ms is None or open_ms <= h) and (close_ms is None or h < close_ms)
                 and tape.volume(h - DAY_MS, h) >= MIN_VOLUME
                 and (cat not in HORIZON_CATEGORIES or (eet is not None and 0 < eet - h <= HORIZON_MS))]
        if not hours:
            continue
        first, got = hours[0], decision_hours.get(k, set())
        for h in hours:
            if h not in covered:
                continue
            ok = h in got
            pairs += 1
            recorded += ok
            c = by_cat.setdefault(cat, [0, 0])
            c[0], c[1] = c[0] + 1, c[1] + ok
            if not ok:
                missed_first += h == first
                missed_later += h != first
            ev = m.get('event_ticker') or k
            events[ev] = events.get(ev, False) or ok
    return {'sampled_markets': len(sample), 'pairs': pairs, 'recorded': recorded,
            'share': round(recorded / pairs, 4) if pairs else None,
            'by_category': {c: {'pairs': n, 'recorded': r, 'share': round(r / n, 4)} for c, (n, r) in sorted(by_cat.items())},
            'missed_first_eligible_hour': missed_first, 'missed_later_hours': missed_later,
            'events': len(events), 'events_with_no_recorded_pair': sum(1 for v in events.values() if not v),
            'no_category': no_category, 'no_tape': no_tape}


def horizon_gap(open_markets: list[dict], series: dict[str, list], now_ms: int) -> dict:
    """Frozen (b), review point 3: among the open Economics and Financials markets in the public listing, those whose
    expected_expiration_time is within 7 days while their close_time is not (the recorder, listing by close window,
    cannot hold them). Counts by category, and how many list volume_24h >= min_volume_24h."""
    out: dict[str, dict] = {c: {'open': 0, 'gap': 0, 'gap_liquid': 0} for c in HORIZON_CATEGORIES}
    for m in open_markets:
        ev, t = m.get('event_ticker') or '', m.get('ticker') or ''
        name = kb.series_of(ev, series) if ev else None
        cat = (series.get(name) or [None])[0] if name else None
        if cat not in HORIZON_CATEGORIES or t.startswith(EXCLUDED_PREFIX):
            continue
        eet, close = _ms(m.get('expected_expiration_time')), _ms(m.get('close_time'))
        out[cat]['open'] += 1
        if eet is not None and 0 < eet - now_ms <= HORIZON_MS and (close is None or close - now_ms > HORIZON_MS):
            out[cat]['gap'] += 1
            try:
                out[cat]['gap_liquid'] += float(m.get('volume_24h_fp') or m.get('volume_24h') or 0) >= MIN_VOLUME
            except (TypeError, ValueError):
                pass
    return out


def listed_vs_tape(rec: Recording, tapes: dict[str, Tape | None], lo: int, hi: int) -> dict:
    """Frozen (b): at each re-list in [lo, hi), each sampled candidate's listed volume_24h against its tape's sum
    over the 24 hours before the re-list (pairs, both at or over min_volume_24h, the tape over it while the listing
    was under the recorder's margin)."""
    pairs = agree = missed = 0
    for r in kb._records(rec.root / 'universe', rec.days, marker='"event":"relist"'):
        if not lo <= r['t'] < hi:
            continue
        for k, vol, _ in r.get('candidates') or []:
            tape = tapes.get(k)
            if tape is None:
                continue
            v = tape.volume(r['t'] - DAY_MS, r['t'])
            pairs += 1
            agree += (vol >= MIN_VOLUME) == (v >= MIN_VOLUME)
            missed += v >= MIN_VOLUME and vol < kb.MIN_VOLUME_24H
    return {'pairs': pairs, 'agree_on_min_volume': agree, 'tape_over_listed_under_margin': missed}


# ---------------------------------------------------------------- the frozen code (Frozen (a))

def frozen_block(text: str | None) -> str | None:
    """The recorder's frozen rule as text: its constants block (from ``# ---- Frozen for`` to ``# ---- operating
    constants``) and the ``_rank`` and ``select`` functions; None when a marker is missing."""
    if not text:
        return None
    a, b = text.find('# ---- Frozen for'), text.find('# ---- operating constants')
    funcs = [re.search(rf'\ndef {name}\(.*?(?=\n\n\n)', text, re.S) for name in ('_rank', 'select')]
    if a < 0 or b < a or not all(funcs):
        return None
    return text[a:b] + ''.join(f.group(0) for f in funcs)


def _git_show(spec: str) -> str | None:
    try:
        return subprocess.run(['git', 'show', spec], cwd=REPO, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def _git_time(commit: str) -> int | None:
    """A commit's committer time, epoch ms."""
    try:
        out = subprocess.run(['git', 'show', '-s', '--format=%ct', commit], cwd=REPO, capture_output=True, text=True,
                             check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return int(out) * 1000 if out.isdigit() else None


def frozen_check(study_commit: str | None = None, recorder_commit: str | None = None,
                 show: Callable[[str], str | None] = _git_show, when: Callable[[str], int | None] = _git_time) -> list[str]:
    """Problems with Frozen (a): a commit not filled or not dated before the window opens, this module differing
    from its copy at ``study_commit``, the toml's ``[fixed]`` values (but the two commits) differing from theirs
    there, the recorder's frozen rule differing from its copy at ``recorder_commit``. Empty: frozen."""
    sc = FIX['study_commit'] if study_commit is None else study_commit
    rc = FIX['recorder_commit'] if recorder_commit is None else recorder_commit
    out = [f'{n} is not a commit: {c!r}' for n, c in (('study_commit', sc), ('recorder_commit', rc))
           if not re.fullmatch(r'[0-9a-f]{40}', str(c))]
    if out:
        return out
    for name, c in (('study_commit', sc), ('recorder_commit', rc)):
        at = when(c)
        if at is None or at >= WINDOW[0]:
            out.append(f'{name} {c[:12]} is not dated before the window opens ({kb.iso(at)})')
    if show(f'{sc}:{MODULE_PATH}') != (REPO / MODULE_PATH).read_text(encoding='utf-8'):
        out.append(f'{MODULE_PATH} differs from study_commit {sc[:12]}')
    try:
        then = tomllib.loads(show(f'{sc}:{TOML_PATH}') or '').get('fixed') or {}
    except tomllib.TOMLDecodeError:
        then = {}
    pins = ('study_commit', 'recorder_commit')
    if {k: v for k, v in then.items() if k not in pins} != {k: v for k, v in dict(FIX).items() if k not in pins}:
        out.append(f'the [fixed] values of {TOML_PATH} differ from study_commit {sc[:12]}')
    then, now = frozen_block(show(f'{rc}:{RECORDER_PATH}')), frozen_block((REPO / RECORDER_PATH).read_text(encoding='utf-8'))
    if then is None or then != now:
        out.append(f"{RECORDER_PATH}'s frozen rule differs from recorder_commit {rc[:12]}")
    return out


# ---------------------------------------------------------------- sources fetched at the look (never in tests)

class PublicSources:
    """Kalshi's public tape, market objects and settled listing, and the T-bill series: read at the look only."""

    def tape(self, ticker: str, lo: int, hi: int) -> list[dict] | None:
        """Every print of ``ticker`` in [lo, hi) from /markets/trades and /historical/trades (by trade_id), each as
        Kalshi prints it; None when the fetch fails."""
        rows: dict = {}
        try:
            for ep in ('/markets/trades', '/historical/trades'):
                cursor = None
                while True:
                    q = {'ticker': ticker, 'min_ts': lo // 1000, 'max_ts': hi // 1000 + 1, 'limit': 1000}
                    if cursor:
                        q['cursor'] = cursor
                    d = kalshi.get(ep, q)
                    for t in d.get('trades') or []:
                        ms = _ms(t.get('created_time'))
                        if ms is None or not lo <= ms < hi:
                            continue
                        key = t.get('trade_id') or (ms, t.get('yes_price_dollars'), t.get('count_fp'), t.get('taker_side'))
                        rows.setdefault(key, {'ms': ms, 'yes': float(t.get('yes_price_dollars', t.get('yes_price', 0)) or 0),
                                              'count': float(t.get('count_fp', t.get('count', 0)) or 0),
                                              'taker': t.get('taker_side') or None,
                                              'block': bool(t.get('is_block_trade'))})
                    cursor = d.get('cursor')
                    if not cursor or not d.get('trades'):
                        break
        except Exception:  # noqa: BLE001 - a market whose tape cannot be read counts against the tape share
            return None
        return list(rows.values())

    def outcomes(self, tickers) -> dict[str, dict]:
        out = {}
        for t in tickers:
            for path in (f'/markets/{t}', f'/historical/markets/{t}'):
                try:
                    m = kalshi.get(path).get('market') or {}
                except Exception:  # noqa: BLE001 - not found live: try the historical copy
                    continue
                if m:
                    out[t] = {k: m.get(k) for k in ('result', 'status', 'settlement_ts', 'close_time')}
                    break
            if t not in out:  # reading 18: a failed fetch is never read as an unsettled position
                raise SystemExit(f'{EXPERIMENT}: the market object of {t} could not be read; the look stops')
        return out

    def listing(self, series: list[str], lo: int, hi: int) -> list[dict]:
        return [m | {'series_ticker': s} for s in series for m in kalshi.settled_markets(s, lo // 1000, hi // 1000)]

    def open_markets(self) -> list[dict]:
        http = kb.Http()
        return list(kb._paged(http, '/markets', {'status': 'open', 'limit': kb.LIST_PAGE, 'mve_filter': 'exclude'},
                              'markets'))

    def cash(self) -> tuple[float | None, str | None]:
        from lab.research import cash_hurdle
        return cash_hurdle.cash_rate(cash_hurdle.tbill(), *EXP.holdout)


def series_in(rec: Recording, lo: int, hi: int) -> list[str]:
    """Every series any ``series`` line written in [lo - 6 h, hi) gives one of the three categories."""
    out = set()
    for t, cats in rec.series_lines:
        if lo - kb.SERIES_S * 1000 <= t < hi:
            out |= {s for s, v in cats.items() if isinstance(v, list) and v and v[0] in CATEGORIES}
    return sorted(s for s in out if not s.startswith(EXCLUDED_PREFIX))


def fetch_tapes(src, tickers, lo: int, hi: int, meta: dict[str, Meta] | None = None) -> dict[str, Tape | None]:
    out = {}
    for k in sorted(tickers):
        rows = src.tape(k, lo, hi)
        out[k] = None if rows is None else Tape(rows, (meta or {}).get(k, Meta(k, '', '', '', None, None, '', 1.0)).structure)
    return out


# ---------------------------------------------------------------- the look

def evaluate(rec: Recording, src) -> dict:
    """Everything the look computes, in the toml's order: coverage (bar 1) first; P&L only when it holds."""
    per_hour = cycles(rec)
    covered = covered_hours(per_hour)
    hours = window_hours()
    hour_share = sum(1 for h in hours if h in covered) / len(hours)
    sc = scan(rec, covered)
    settle_by = WINDOW[1] + 7 * DAY_MS  # settled by the window end + 7 days (before 2027-03-20)
    listing = src.listing(series_in(rec, *WINDOW), WINDOW[0], settle_by + DAY_MS)
    sample = universe_sample(listing, settle_by)
    universe = universe_check(sample, fetch_tapes(src, [m['ticker'] for m in sample], *tape_span()), rec, covered,
                              sc['hours'])
    tapes = fetch_tapes(src, sc['candidates'], *tape_span(), rec.meta)
    got = {k: t for k, t in tapes.items() if t is not None}
    tape_share = len(got) / len(tapes) if tapes else None
    quotes = simulate(rec, covered, got)
    q = quotes['queue']
    outcomes = src.outcomes(sorted({x.ticker for qs in quotes.values() for x in qs}))
    rows = fill_rows(q, rec.meta, outcomes)
    filled = sum(r['contracts'] for r in rows)
    unsettled = sum(r['contracts'] for r in rows if r['result'] == 'unsettled')
    cov = {'hours': len(hours), 'covered_hours': sum(1 for h in hours if h in covered), 'hour_share': round(hour_share, 4),
           'universe_share': universe['share'], 'universe': universe, 'tape_markets': len(tapes),
           'tape_fetched': len(got), 'tape_share': None if tape_share is None else round(tape_share, 4),
           'filled_contracts': filled, 'unsettled_contracts': unsettled,
           'unsettled_share': round(unsettled / filled, 4) if filled else 0.0,
           'polls': sc['polls'], 'decision_times': sc['decision_times'], 'quotes': len(q)}
    out = {'coverage': cov, 'untestable': coverage_bar(cov)}
    if out['untestable']:
        return out  # FAIL as untestable: nothing is scored
    out['selected'] = stats(rows, q)
    out['diagnostics'] = diagnostics(quotes, rows, rec.meta, outcomes)
    out['cash_rate'], out['cash_reason'] = src.cash()
    out['reasons'] = bars(out['selected'], out['cash_rate'])
    return out


def diagnostics(quotes: dict[str, list[Quote]], rows: list[dict], meta: dict[str, Meta], outcomes: dict) -> dict:
    """Beside the verdict, never trials, never part of it (the toml's list)."""
    def brief(rs, qs):
        st = stats(rs, qs)
        return {k: st[k] for k in ('fills', 'contracts', 'events', 'net_cents', 't_event', 'through_share')}
    q = quotes['queue']

    def sub(key: str, value: str):
        return [r for r in rows if r[key] == value], [x for x in q if getattr(meta[x.ticker], key) == value]
    out = {'by_category': {c: brief(*sub('category', c)) for c in CATEGORIES},
           'fed_decision': brief(*sub('series', FED_SERIES)),
           'front_of_queue': brief(fill_rows(quotes['front'], meta, outcomes), quotes['front']),
           'pro_rata': brief(fill_rows(quotes['pro_rata'], meta, outcomes), quotes['pro_rata']),
           'haircut_1c': brief(fill_rows(q, meta, outcomes, haircut=HAIRCUT_DIAG), q),
           'zero_fee_gross': brief(fill_rows(q, meta, outcomes, fees=False), q),
           'fill_rate': {'quotes': len(q), 'filled_any': sum(1 for x in q if x.fills),
                         'contracts_quoted': QUOTE * len(q), 'contracts_filled': sum(x.filled for x in q)},
           'through_vs_at': {k: sum(r['contracts'] for r in rows if r['kind'] == k) for k in ('at', 'through', 'cross')}}
    buckets = ((0, 24), (24, 72), (72, 168), (168, None))
    out['hours_to_expiry'] = {f'{lo}-{hi or "inf"}h': brief([r for r in rows if r['hours_to_expiry'] is not None
                                                            and lo <= r['hours_to_expiry'] < (hi or INF)], [])
                              for lo, hi in buckets}
    loss = [dict(r, net=-r['b'] - r['fee'] / r['contracts'], result='no', result_date='unsettled')
            if r['result'] == 'unsettled' else r for r in rows]
    out['unsettled_as_total_loss'] = brief(loss, q)
    return out


def guard(prior: dict, today: date, force: bool, frozen: list[str]) -> bool:
    """The refusals, before any recorded or public data is read: a second look, a look before ``look_after``, a look
    whose code is not the frozen one, each without ``--force``. Returns whether the look is early."""
    if prior.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the look was already taken on {prior['holdout'].get('at')}; re-running "
                         'needs --force, is recorded as contaminated and cannot change the verdict')
    early = today < LOOK_AFTER
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the one look is on or after {LOOK_AFTER}; an earlier look needs --force and fails')
    if frozen and not force:
        raise SystemExit(f"{EXPERIMENT}: refused, the scoring code is not the frozen one: {'; '.join(frozen)}")
    return early


def look(previous: dict | None, load: Callable[[], Recording], src, *, today: date, force: bool = False,
         frozen: list[str] | None = None, trials: Path | None = None) -> dict:
    """The one look (``guard`` first; ``load`` reads the recording only after it). A forced look is recorded as early
    or contaminated and fails; a forced second look keeps the first look's verdict. After ``must_look_by`` with no
    look taken: FAIL (not run), nothing read or scored."""
    prior = previous or {}
    frozen = frozen_check() if frozen is None else frozen
    early = guard(prior, today, force, frozen)
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    base = {'experiment': EXPERIMENT, 'study': STUDY, 'run_at': at}
    if today > MUST_LOOK_BY and not prior.get('holdout'):
        return {**prior, **base, 'verdict': 'no edge', 'holdout': {'at': at, 'not_run': True},
                'summary': {'verdict_reason': f'FAIL (not run): no look was taken by {MUST_LOOK_BY}'}}
    provenance = registry.provenance_start()
    ev = evaluate(load(), src)
    sel = ev.get('selected') or {}
    if ev['untestable']:
        v, why = 'no edge', 'FAIL as untestable: ' + '; '.join(ev['untestable'])
    elif ev['reasons']:
        v, why = 'no edge', 'FAIL: ' + '; '.join(ev['reasons'])
    else:
        v, why = 'edge', 'PASS: all six bars hold'
    contaminated = bool(prior.get('holdout')) or bool(frozen)
    if early or contaminated:
        why += ' (' + ', '.join(x for x, on in (('early look', early), ('repeated look', bool(prior.get('holdout'))),
                                                 ('code not frozen', bool(frozen))) if on) + ': fails by rule)'
    verdict = prior.get('verdict') if prior.get('holdout') else ('no edge' if (early or frozen) else v)
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study', 'config': {'rule': 'queue'},
                             'start': EXP.holdout[0], 'end': EXP.holdout[1], 'trades': sel.get('fills'),
                             'events': sel.get('events'), 'mean_pnl': sel.get('net_per_contract'),
                             't_stat': sel.get('t_event'), 't_date': sel.get('t_date'), 'roc_ann': sel.get('roc')}],
                           registry.input_fingerprint({'coverage': ev['coverage'], 'selected': sel}), provenance,
                           path=trials or TRIALS, default=float)
    hold = {'at': at, 'early_look': early, 'frozen_problems': frozen, **ev}
    return {**prior, **base, 'verdict': verdict, 'holdout': hold,
            'previous_holdouts': [*(prior.get('previous_holdouts') or []), *([prior['holdout']] if prior.get('holdout') else [])],
            'contaminated': contaminated, 'summary': {'verdict_reason': why}}


def status(rec: Recording, today_ms: int) -> dict:
    """Frozen (d): counts only so far in the window (polls, covered hours, decision times, markets that met every
    condition but the tape's volume), never a fill, an outcome or P&L."""
    hi = min(WINDOW[1], today_ms // HOUR_MS * HOUR_MS)
    if hi <= WINDOW[0]:
        return {'note': 'the forward window has not started'}
    covered = covered_hours(cycles(rec))
    sc = scan(rec, covered, (WINDOW[0], hi))
    hours = window_hours(WINDOW[0], hi)
    return {'through': kb.iso(hi), 'hours': len(hours), 'covered_hours': sum(1 for h in hours if h in covered),
            'polls': sc['polls'], 'decision_times': sc['decision_times'], 'book_eligible_markets': len(sc['candidates']),
            'note': 'counts only; quotes and fills need the tape, read at the look'}


def feasibility(rec: Recording, src, lo: int, hi: int, now_ms: int) -> dict:
    """Frozen (b), on pre-window days only (refused on any window hour): the universe check's counts (no book, fill or
    P&L), the listed volume_24h against the tape, and the horizon gap of the open public listing."""
    if hi > WINDOW[0]:
        raise SystemExit(f'{EXPERIMENT}: Frozen (b) reads pre-window days only (before {EXP.holdout[0]})')
    covered = covered_hours(cycles(rec))
    sc = scan(rec, covered, (lo, hi))
    sample = universe_sample(src.listing(series_in(rec, lo, hi), lo, hi + 8 * DAY_MS), hi + 7 * DAY_MS)
    tapes = fetch_tapes(src, [m['ticker'] for m in sample], lo - DAY_MS, hi)
    series = rec.series_lines[-1][1] if rec.series_lines else {}
    return {'from': kb.iso(lo), 'to': kb.iso(hi), 'universe': universe_check(sample, tapes, rec, covered, sc['hours'], (lo, hi)),
            'listed_vs_tape': listed_vs_tape(rec, tapes, lo, hi),
            'horizon_gap': horizon_gap(src.open_markets(), series, now_ms)}


def write_markdown(res: dict, path: Path) -> None:
    lines = ['# Kalshi maker premium with a recorded queue position (forward, QUEUE row 96)', '',
             f"**{(res.get('summary') or {}).get('verdict_reason', 'Forward window open; no look yet.')}**", '',
             'One rule: a 10-contract bid joining the favourite best bid at 80-99c, filled only after the recorded queue '
             'ahead of it trades, stressed maker fee on every series. Diagnostics are not trials.', '']
    for key, title in (('status', 'Forward window so far (counts only)'), ('feasibility', 'Frozen (b), pre-window'),
                       ('holdout', 'The look')):
        if res.get(key):
            lines += [f'## {title}', '', '```', json.dumps(res[key], indent=1, default=str), '```', '']
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}', description=__doc__.split('\n')[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--status', action='store_true')
    g.add_argument('--feasibility', action='store_true')
    g.add_argument('--look', action='store_true')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--from', dest='lo')
    ap.add_argument('--to', dest='hi')
    ap.add_argument('--root', type=Path, default=None, help='the recorder root (default: <DESK_DATA_DIR>/kalshi_books)')
    args = ap.parse_args(argv)
    if args.look:  # the one look needs its research-review first (#2184), before anything is read
        registry.holdout_review(EXPERIMENT)
    path = RESULTS / f'{STUDY}.json'
    res = json.loads(path.read_text()) if path.exists() else {'experiment': EXPERIMENT, 'study': STUDY, 'holdout': None}
    root = args.root or kb.default_root()
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    if args.status:
        res['status'] = status(Recording(root), now)
    elif args.feasibility:
        if not (args.lo and args.hi):
            raise SystemExit(f'{EXPERIMENT}: --feasibility needs --from and --to (UTC dates, pre-window)')
        lo, hi = _day_ms(args.lo), _day_ms(args.hi)
        if hi > WINDOW[0]:  # before any file is opened
            raise SystemExit(f'{EXPERIMENT}: Frozen (b) reads pre-window days only (before {EXP.holdout[0]})')
        res['feasibility'] = feasibility(Recording(root, hi - 1), PublicSources(), lo, hi, now)
    else:
        res = look(res, lambda: Recording(root), PublicSources(), today=datetime.now(timezone.utc).date(),
                   force=args.force)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(json.dumps(res.get('summary') or res.get('status') or res.get('feasibility'), default=str)[:2000])


if __name__ == '__main__':
    main()

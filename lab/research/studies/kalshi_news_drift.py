"""News drift on Kalshi event markets (Hong & Stein 1999; Gil & Levitt 2007), on the production public tape.

    python -m lab.research.studies.kalshi_news_drift --fetch    # download and cache the dev window's tape only
    python -m lab.research.studies.kalshi_news_drift            # development window only (appends the 4 trials)
    python -m lab.research.studies.kalshi_news_drift --holdout  # the one holdout look of the dev-selected rule
                                                       # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/kalshi-event-news-drift.toml`` (pre-registered 2026-11-13, #2630; amended on PR #2631
before any data was read). The toml is the specification; this module implements it as written:

* Universe: series whose ``/series`` category (read on the run day) is one of ``CATEGORIES``, not KXMVE combos.
  Settled markets from ``/markets?status=settled`` and ``/historical/markets``; result yes/no.
* Quote at an hour: the hourly candle (``period_interval`` 60) ending exactly at that hour, two-sided (bid > 0,
  ask < 1) with spread <= 5c, else no quote. Kalshi's candles are sparse (an hour appears only when the book or
  trades changed), so a quiet hour has no quote by this definition.
* Signal at hour t: quotes at t and t - L, |mid(t) - mid(t - L)| >= J, cumulative candle volume at or before t
  >= 5,000, the market open at least L + 1 hours before t and its ``latest_expiration_time`` (fixed at listing) at
  most ``max_days_to_close`` days after the entry. Side: the direction of the move (follow).
* Entry: the candle ending at t + 1 hour, quoted as above; YES at ask + 1c, NO at 1 - bid + 1c; 15c..85c, else no
  trade (counted). Windows split on the entry time. P&L per contract: settlement 1/0 of the bought side minus the
  price and ``stressed_fee`` (ceil(0.07 P (1-P)) to the cent, every series).
* One trade per market per rule and at most three per event; held to settlement. Capacity min(10% of the entry
  hour's candle volume, 100) contracts; a $10,000 bankroll, capital locked from entry to settlement.
* Control: per trade, a market of another event in the same category passing the same market, quote and liquidity
  filters at t with |move over L| < 2c, bought on the same side at its own t + 1 hour quote within 2c of the trade's
  price; each control market used once per rule; the comparison is clustered by the trade's event.
* Grid J in {0.10, 0.20} x L in {1, 6}: four trials. Selection: highest dev event-clustered t among rules with
  >= ``min_dev_trades`` trades; it goes to the holdout only if dev net > 0, event t >= 2 and its mean beats the
  control's on the matched trades. Holdout bar: ``holdout_bar``.

Readings of clauses the toml leaves open (fixed here before any outcome was read, stated in the PR):

* "the first signal": a market's first signal under the rule (over all the candles read) is its only chance; if its
  entry fails (no quote at t + 1 hour, or outside 15-85c) the market gives no trade for that rule.
* "at most three per event": the first three trades of the event by entry time, then ticker.
* Control ties "by cumulative volume at t then lowest ticker": the higher cumulative volume first. Trades claim
  controls in order of entry time, then ticker. A control's own entry also needs the quote definition at t + 1 hour.
* Feasibility "signals": markets whose first signal at J = 0.10, L = 1 has its entry in the dev window (before the
  entry filters). Categories under 50 are dropped from every rule (and the holdout reuses the dev list).
* Bankroll size: whole contracts, floor(min(10% of the entry candle's volume, 100)), then as many as free cash
  covers at price + fee; a trade with size 0 still counts per contract. Return annualized as a CAGR over the
  window's calendar days.
* Download pre-filters (necessary conditions only, never outcomes): a market whose final ``volume_fp`` is under
  5,000 cannot reach 5,000 cumulative at any t, and one whose possible entry span
  [max(window start, latest expiry - max_days, open + L_min + 2 h), min(window end, close + 1 h)] is empty has no
  candle it could enter on. The listing keeps markets closing from one hour before the window to its end + 32 days
  (a market closes by its latest expiry). These read ``close_time`` only as "no candle after it", never to select
  on an outcome; ``sample.prefilter_drops`` counts each reason.
* A control's entry price needs only to be within 2c of the trade's (the toml puts no 15-85c band on it). The fee
  is charged on the price paid, 1c included. ``latest_expiration_time`` is the API's value on the run day.
"""
from __future__ import annotations

import argparse
import json
import math
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.predmarkets import kalshi
from lab.predmarkets.event_match import stressed_fee
from lab.research import cash_hurdle, registry
from lab.research.studies.kalshi_weather import cluster_t

EXPERIMENT = 'kalshi-event-news-drift'
STUDY = 'kalshi_news_drift'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = kalshi.CACHE / 'news_drift'
CATEGORIES = ('Politics', 'Elections', 'Economics', 'World', 'Entertainment', 'Science and Technology', 'Companies',
              'Health', 'Social', 'Transportation')
HOUR = 3600
DAY = 86400
EPS = 1e-9
MAX_SPREAD = 0.05            # quote: two-sided, spread <= 5c
MIN_CUM_VOLUME = 5000        # liquidity: cumulative contracts at or before t
HAIRCUT = 0.01               # entry at the ask + 1c
BAND = (0.15, 0.85)          # entry price band
CONTROL_MOVE = 0.02          # control: |move over L| < 2c
CONTROL_PRICE = 0.02         # control: entry price within 2c
CAPACITY_SHARE = 0.10
CAPACITY_MAX = 100
BANKROLL = 10_000.0
PER_EVENT = 3
MIN_CATEGORY_SIGNALS = 50
FEASIBILITY_RULE = (0.10, 1)
DEV_T = 2.0
HOLD_T_EVENT = 2.24          # two looks in the family at 2.5% one-sided each
HOLD_T = 2.0
CASH_SPREAD = 0.02
EXIT_HOURS = 24              # secondary: exit at the bid after 24 hours
MAX_CANDLES = 5000           # Kalshi's per-request candle limit
WORKERS = 4
KEEP = ('ticker', 'event_ticker', 'result', 'open_time', 'close_time', 'latest_expiration_time', 'settlement_ts',
        'volume_fp')
PRICE_BUCKETS = (0.15, 0.30, 0.50, 0.70, 0.85 + EPS)


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'J': [float(j) for j in exp.grid['J']],
            'L': [int(x) for x in exp.grid['L']], 'max_days': int(f['max_days_to_close']),
            'min_dev_trades': int(f['min_dev_trades']), 'min_holdout_events': int(f['min_holdout_events'])}


def _sec(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        return int(datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp())
    except ValueError:
        return None


def _window(window) -> tuple[int, int]:
    """[start, end) in unix seconds; dates are inclusive UTC days."""
    lo = int(pd.Timestamp(window[0], tz='UTC').timestamp())
    return lo, int((pd.Timestamp(window[1], tz='UTC') + pd.Timedelta(days=1)).timestamp())


def _r(x, nd=5):
    return None if x is None or not np.isfinite(x) else round(float(x), nd)


# ---------------------------------------------------------------- universe and markets

def universe(series: list[dict]) -> dict[str, str]:
    """Series ticker -> category for the study's categories; KXMVE combos out."""
    return {s['ticker']: s['category'] for s in series
            if s.get('category') in CATEGORIES and not str(s.get('ticker', '')).startswith('KXMVE')}


def listing(series: str, lo: int, hi: int, live: bool = True) -> list[dict]:
    """Settled markets of one series closing in [lo, hi), from the historical endpoint and, with ``live``, the live
    one (markets settled after the exchange's historical cutoff), cached per window."""
    path = CACHE / 'markets' / f'{series}_{lo}_{hi}.json'
    cached = kalshi._read_cache(path)
    if cached is not None:
        return cached
    seen: dict[str, dict] = {}
    sources = [('/historical/markets', {'series_ticker': series}, lo)]
    if live:
        sources.insert(0, ('/markets', {'series_ticker': series, 'status': 'settled', 'min_close_ts': lo,
                                        'max_close_ts': hi}, None))
    for p, params, stop in sources:
        for m in kalshi._page(p, params, stop_before_close_ts=stop):
            ct = _sec(m.get('close_time'))
            if ct is not None and lo <= ct < hi:
                seen.setdefault(m['ticker'], {k: m.get(k) for k in KEEP})
    out = sorted(seen.values(), key=lambda m: (m['close_time'], m['ticker']))
    path.parent.mkdir(parents=True, exist_ok=True)
    kalshi._write_cache(path, out)
    return out


def _float(x) -> float | None:
    try:
        return None if x in (None, '') else float(x)
    except (TypeError, ValueError):
        return None


def prefilter(rows: list[dict], series: str, category: str, window, cfg: dict,
              drops: Counter | None = None) -> list[dict]:
    """Markets that could enter in ``window``: result yes/no, a listed latest expiry, final volume >= 5,000 and a
    non-empty possible entry span (module docstring). Neither condition reads an outcome or a price. ``drops``
    counts each reason a listed market left."""
    lo, hi = _window(window)
    drops = Counter() if drops is None else drops
    out = []
    for m in rows:
        o, c, lexp = _sec(m.get('open_time')), _sec(m.get('close_time')), _sec(m.get('latest_expiration_time'))
        vol = _float(m.get('volume_fp'))
        reason = ('result' if m.get('result') not in ('yes', 'no') else 'missing_time' if None in (o, c, lexp)
                  else 'missing_volume' if vol is None else 'volume' if vol < MIN_CUM_VOLUME else None)
        if reason is None and max(lo, lexp - cfg['max_days'] * DAY, o + (min(cfg['L']) + 2) * HOUR) \
                > min(hi - 1, c + HOUR):
            reason = 'no_entry_span'
        if reason:
            drops[reason] += 1
            continue
        out.append({'ticker': m['ticker'], 'event': m['event_ticker'], 'series': series, 'category': category,
                    'result': m['result'], 'open': o, 'close': c, 'lexp': lexp,
                    'settle': _sec(m.get('settlement_ts')) or c, 'volume': vol})
    return out


def _fetch_candles(series: str, ticker: str, start: int, end: int, historical: bool) -> list[list]:
    """Hourly candles [t, bid, ask, volume] of one market over [start, end], in chunks under Kalshi's limit.
    Historical markets come from /historical/markets/{t}/candlesticks, later ones from the series endpoint; a 404
    on one tries the other, and a 404 on both is an empty history."""
    rows: dict[int, list] = {}
    s = start
    while s < end:
        e = min(end, s + (MAX_CANDLES - 1) * HOUR)
        params = {'start_ts': s, 'end_ts': e, 'period_interval': 60}
        q = urllib.parse.quote(ticker, safe='')
        paths = [f'/historical/markets/{q}/candlesticks', f'/series/{series}/markets/{q}/candlesticks']
        got = None
        for p in (paths if historical else paths[::-1]):
            try:
                got = kalshi.get(p, params).get('candlesticks') or []
                break
            except RuntimeError as err:
                if '404' not in str(err):
                    raise
        for c in got or []:
            sc = kalshi._slim_candle(c)
            rows[int(sc['t'])] = [int(sc['t']), sc['bid'], sc['ask'], sc['vol']]
        s = e
    return [rows[t] for t in sorted(rows)]


def event_candles(event: str, markets: list[dict], window, cutoff: int) -> dict[str, list[list]]:
    """Candles of one event's markets from each market's open to the window end + 26 hours (the secondary 24-hour
    exit), cached per window and event: a market spanning both windows is read again to the holdout's end, never
    served the dev run's truncated history."""
    series = markets[0]['series']
    path = CACHE / 'candles' / f'{window[0]}_{window[1]}' / series / f'{event}.json'
    out = kalshi._read_cache(path) or {}
    missing = [m for m in markets if m['ticker'] not in out]
    if not missing:
        return out
    _, hi = _window(window)
    for m in missing:
        start = m['open'] - m['open'] % HOUR
        end = min(m['close'] + HOUR, hi + (EXIT_HOURS + 2) * HOUR)
        out[m['ticker']] = _fetch_candles(series, m['ticker'], start, end, m['settle'] < cutoff)
    path.parent.mkdir(parents=True, exist_ok=True)
    kalshi._write_cache(path, out)
    return out


def load(window, cfg: dict, refresh_series: bool = True) -> tuple[list[dict], dict[str, list[list]], dict]:
    """Prefiltered markets and their candles for ``window`` plus the sample counts."""
    series = kalshi.all_series(refresh=refresh_series)
    cats = universe(series)
    lo, hi = _window(window)
    close_hi = hi + (cfg['max_days'] + 2) * DAY  # an entry needs latest expiry <= entry + max_days
    cutoff = _sec(kalshi.get('/historical/cutoff').get('market_settled_ts')) or 0
    names = sorted(cats)
    # A market closing in the hour before lo can still enter at lo. Every market the study can use expires by its
    # latest expiry, within max_days of an entry in the window, so before close_hi: when that is before the
    # historical cutoff (the dev window), all of them are on the historical endpoint and the live one is skipped.
    live = close_hi >= cutoff
    with ThreadPoolExecutor(WORKERS) as ex:
        listed = list(ex.map(lambda s: listing(s, lo - HOUR, close_hi, live), names))
    mk, drops = [], Counter()
    for s, rows in zip(names, listed):
        mk += prefilter(rows, s, cats[s], window, cfg, drops)
    by_event: dict[str, list[dict]] = defaultdict(list)
    for m in mk:
        by_event[m['event']].append(m)
    candles: dict[str, list[list]] = {}
    events = sorted(by_event)
    done = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for got in ex.map(lambda e: event_candles(e, by_event[e], window, cutoff), events):
            candles.update(got)
            done += 1
            if done % 500 == 0:
                print(f'candles: {done}/{len(events)} events, {kalshi.STATS}', flush=True)
    sample = {'window': list(window), 'series_in_categories': len(names),
              'series_listed_markets': int(sum(len(r) for r in listed)), 'markets_prefiltered': len(mk),
              'events_prefiltered': len(by_event), 'prefilter_drops': dict(drops), 'historical_cutoff': cutoff,
              'live_endpoint_listed': live,
              'series_read_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    return mk, {m['ticker']: candles.get(m['ticker']) or [] for m in mk}, sample


# ---------------------------------------------------------------- the rule

@dataclass
class Market:
    ticker: str
    event: str
    series: str
    category: str
    result: str
    open: int
    close: int
    lexp: int
    settle: int
    t: np.ndarray
    bid: np.ndarray
    ask: np.ndarray
    vol: np.ndarray
    cum: np.ndarray = field(init=False)
    ok: np.ndarray = field(init=False)
    mid: np.ndarray = field(init=False)
    idx: dict = field(init=False)

    def __post_init__(self):
        self.cum = np.cumsum(self.vol)
        with np.errstate(invalid='ignore'):
            self.ok = (np.isfinite(self.bid) & np.isfinite(self.ask) & (self.bid > 0) & (self.ask < 1)
                       & (self.ask >= self.bid) & (self.ask - self.bid <= MAX_SPREAD + EPS))
        self.mid = (self.bid + self.ask) / 2
        self.idx = {int(x): i for i, x in enumerate(self.t)}

    def quoted(self, ts: int) -> int | None:
        """Index of the candle ending exactly at ``ts`` if it carries a quote, else None."""
        i = self.idx.get(int(ts))
        return i if i is not None and self.ok[i] else None

    def eligible(self, i: int, L: int, max_days: int) -> int | None:
        """Index of the quote L hours before candle ``i`` when the market, quote and liquidity filters pass at
        candle ``i``'s hour (everything known at t), else None."""
        t = int(self.t[i])
        if not self.ok[i] or self.cum[i] < MIN_CUM_VOLUME - EPS or self.open > t - (L + 1) * HOUR \
                or self.lexp > t + HOUR + max_days * DAY:
            return None
        return self.quoted(t - L * HOUR)


def markets_from(mk: list[dict], candles: dict[str, list[list]], drop: set[str] = frozenset()) -> list[Market]:
    out = []
    for m in mk:
        rows = candles.get(m['ticker']) or []
        if not rows or m['category'] in drop:
            continue
        a = np.array([[r[0], np.nan if r[1] is None else r[1], np.nan if r[2] is None else r[2], r[3] or 0.0]
                      for r in rows], dtype=float)
        out.append(Market(m['ticker'], m['event'], m['series'], m['category'], m['result'], m['open'], m['close'],
                          m['lexp'], m['settle'], a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3]))
    return out


def first_signal(m: Market, J: float, L: int, max_days: int) -> tuple[int, int, float] | None:
    """(candle index at t, index at t - L, move) of the market's first signal, else None."""
    for i in range(len(m.t)):
        j = m.eligible(i, L, max_days)
        if j is None:
            continue
        move = float(m.mid[i] - m.mid[j])
        if abs(move) >= J - EPS:
            return i, j, move
    return None


def entry_price(m: Market, k: int, side: str, haircut: float = HAIRCUT) -> float:
    return round(float(m.ask[k] + haircut if side == 'yes' else 1 - m.bid[k] + haircut), 4)


def in_band(price: float) -> bool:
    return BAND[0] - EPS <= price <= BAND[1] + EPS


def exit_24h(m: Market, k: int, side: str, win: int) -> float:
    """Secondary: the bought side's bid on the last quoted candle within 24 hours after entry, less the exit fee;
    the settlement value when the market closed inside the 24 hours or no later quote exists."""
    entry = int(m.t[k])
    target = entry + EXIT_HOURS * HOUR
    if m.close <= target:
        return float(win)
    hi = int(np.searchsorted(m.t, target, side='right'))
    for i in range(hi - 1, k - 1, -1):
        if m.ok[i]:
            value = float(m.bid[i] if side == 'yes' else 1 - m.ask[i])
            return value - stressed_fee(round(value, 2))
    return float(win)


def signals(markets: list[Market], J: float, L: int, cfg: dict, window, follow: bool = True) -> tuple[pd.DataFrame, Counter]:
    """Trades of one rule in ``window`` (before the per-event cap) and the count of each way a signal fell out."""
    lo, hi = _window(window)
    rows, counts = [], Counter()
    for mi, m in enumerate(markets):
        s = first_signal(m, J, L, cfg['max_days'])
        if s is None:
            continue
        i, j, move = s
        t = int(m.t[i])
        if not lo <= t + HOUR < hi:
            continue
        counts['signals'] += 1
        k = m.quoted(t + HOUR)
        if k is None:
            counts['no_entry_quote'] += 1
            continue
        side = ('yes' if move > 0 else 'no') if follow else ('no' if move > 0 else 'yes')
        price = entry_price(m, k, side)
        if not in_band(price):
            counts['out_of_band'] += 1
            continue
        win = int(m.result == side)
        fee = stressed_fee(round(price, 2))
        raw = price - HAIRCUT
        rows.append({'market': mi, 'ticker': m.ticker, 'event': m.event, 'series': m.series, 'category': m.category,
                     't': t, 'entry_ts': t + HOUR, 'date': str(pd.Timestamp(t + HOUR, unit='s', tz='UTC').date()),
                     'side': side, 'move': round(move, 4), 'price': price, 'fee': fee, 'win': win,
                     'pnl': win - price - fee, 'pnl_no_haircut': win - raw - stressed_fee(round(raw, 2)),
                     'pnl_exit24': exit_24h(m, k, side, win) - price - fee,
                     'size': math.floor(min(CAPACITY_SHARE * float(m.vol[k]), CAPACITY_MAX) + EPS),
                     'cum_t': float(m.cum[i]), 'settle': m.settle})
    df = pd.DataFrame(rows)
    if len(df):
        df = df.sort_values(['entry_ts', 'ticker'], kind='stable').reset_index(drop=True)
        keep = df.groupby('event').cumcount() < PER_EVENT
        counts['event_cap'] = int((~keep).sum())
        df = df[keep].reset_index(drop=True)
    counts['trades'] = len(df)
    return df, counts


def hour_index(markets: list[Market]) -> dict[tuple[str, int], list[int]]:
    """(category, hour) -> markets with a candle ending at that hour."""
    out: dict[tuple[str, int], list[int]] = defaultdict(list)
    for mi, m in enumerate(markets):
        for x in m.t:
            out[(m.category, int(x))].append(mi)
    return out


def match_controls(trades: pd.DataFrame, markets: list[Market], index, L: int, cfg: dict) -> pd.DataFrame:
    """Each trade's same-price no-move control (module docstring); ``ctrl_pnl`` is NaN without one."""
    used: set[int] = set()
    ctrl_ticker, ctrl_pnl, ctrl_price = [], [], []
    for tr in trades.itertuples(index=False):
        best = None
        for ci in index.get((tr.category, tr.t), ()):
            c = markets[ci]
            if ci in used or ci == tr.market or c.event == tr.event:
                continue
            i = c.idx[tr.t]
            j = c.eligible(i, L, cfg['max_days'])
            if j is None or abs(float(c.mid[i] - c.mid[j])) >= CONTROL_MOVE - EPS:
                continue
            k = c.quoted(tr.t + HOUR)
            if k is None:
                continue
            price = entry_price(c, k, tr.side)
            gap = abs(price - tr.price)
            if gap > CONTROL_PRICE + EPS:
                continue
            key = (round(gap, 6), -float(c.cum[i]), c.ticker)
            if best is None or key < best[0]:
                best = (key, ci, price)
        if best is None:
            ctrl_ticker.append(None)
            ctrl_pnl.append(np.nan)
            ctrl_price.append(np.nan)
            continue
        _, ci, price = best
        used.add(ci)
        win = int(markets[ci].result == tr.side)
        ctrl_ticker.append(markets[ci].ticker)
        ctrl_price.append(price)
        ctrl_pnl.append(win - price - stressed_fee(round(price, 2)))
    return trades.assign(ctrl_ticker=ctrl_ticker, ctrl_price=ctrl_price, ctrl_pnl=ctrl_pnl)


def bankroll(trades: pd.DataFrame, window) -> dict:
    """$10,000, each trade at its capacity size limited by free cash, capital locked from entry to settlement."""
    cash, open_, pnl, filled = BANKROLL, [], 0.0, 0
    for tr in trades.sort_values(['entry_ts', 'ticker'], kind='stable').itertuples(index=False):
        still = []
        for settle, payout in open_:
            if settle <= tr.entry_ts:
                cash += payout
            else:
                still.append((settle, payout))
        open_ = still
        cost = tr.price + tr.fee
        n = min(int(tr.size), int(cash // cost + EPS)) if cost > 0 else 0
        if n <= 0:
            continue
        cash -= n * cost
        open_.append((tr.settle, n * tr.win))
        pnl += n * (tr.win - cost)
        filled += n
    lo, hi = _window(window)
    days = (hi - lo) / DAY
    ret = pnl / BANKROLL
    return {'net_usd': round(pnl, 2), 'return': round(ret, 5), 'contracts': filled,
            'cagr': round((1 + ret) ** (365 / days) - 1, 5) if ret > -1 else -1.0}


def _t(x: pd.Series, by: pd.Series):
    return _r(cluster_t(x.to_numpy(float), by.to_numpy()), 3)


def rule_stats(df: pd.DataFrame, counts: Counter, J: float, L: int, window) -> dict:
    out = {'J': J, 'L': L, 'trades': len(df), 'events': int(df['event'].nunique()) if len(df) else 0,
           'series': int(df['series'].nunique()) if len(df) else 0,
           'funnel': {k: int(v) for k, v in counts.items()}}
    if len(df) < 2:
        return out
    m = df.dropna(subset=['ctrl_pnl'])
    diff = m['pnl'] - m['ctrl_pnl']
    out.update({
        'mean_pnl': _r(df['pnl'].mean()), 't_event': _t(df['pnl'], df['event']), 't_date': _t(df['pnl'], df['date']),
        't_series': _t(df['pnl'], df['series']), 'hit_rate': _r(df['win'].mean(), 4),
        'mean_price': _r(df['price'].mean(), 4), 'mean_fee': _r(df['fee'].mean(), 4),
        'control': {'matched': len(m), 'trade_mean_pnl': _r(m['pnl'].mean()) if len(m) else None,
                    'control_mean_pnl': _r(m['ctrl_pnl'].mean()) if len(m) else None,
                    'diff_mean': _r(diff.mean()) if len(m) else None,
                    't_event': _t(diff, m['event']) if len(m) > 1 else None},
        'bankroll': bankroll(df, window),
        'no_haircut_mean_pnl': _r(df['pnl_no_haircut'].mean()),
        'no_haircut_t_event': _t(df['pnl_no_haircut'], df['event']),
        'exit24_mean_pnl': _r(df['pnl_exit24'].mean()), 'exit24_t_event': _t(df['pnl_exit24'], df['event']),
    })
    return out


def tables(df: pd.DataFrame) -> dict:
    """Secondary: per-category and per-price-bucket P&L of one rule's trades."""
    if not len(df):
        return {'by_category': [], 'by_price': []}

    def rows(key, g_by):
        out = []
        for k, g in df.groupby(g_by, observed=True):
            out.append({key: str(k), 'trades': len(g), 'events': int(g['event'].nunique()),
                        'mean_pnl': _r(g['pnl'].mean()), 't_event': _t(g['pnl'], g['event']) if len(g) > 1 else None,
                        'hit_rate': _r(g['win'].mean(), 4), 'mean_price': _r(g['price'].mean(), 4)})
        return out
    return {'by_category': rows('category', 'category'),
            'by_price': rows('bucket', pd.cut(df['price'], PRICE_BUCKETS, right=False))}


def feasibility(mk: list[dict], candles: dict, markets: list[Market], cfg: dict, window) -> dict:
    """Before any outcome: signals per month and category at J = 0.10, L = 1, the share of markets with hourly
    history, and the categories under ``MIN_CATEGORY_SIGNALS`` that every rule then drops."""
    lo, hi = _window(window)
    J, L = FEASIBILITY_RULE
    per_cat, per_month = Counter(), Counter()
    for m in markets:
        s = first_signal(m, J, L, cfg['max_days'])
        if s is None or not lo <= int(m.t[s[0]]) + HOUR < hi:
            continue
        per_cat[m.category] += 1
        per_month[str(pd.Timestamp(int(m.t[s[0]]) + HOUR, unit='s', tz='UTC'))[:7]] += 1
    listed = Counter(m['category'] for m in mk)
    with_hist = Counter(m['category'] for m in mk if candles.get(m['ticker']))
    drop = sorted(c for c in CATEGORIES if per_cat[c] < MIN_CATEGORY_SIGNALS)
    return {'rule': {'J': J, 'L': L}, 'signals_by_category': {c: per_cat[c] for c in CATEGORIES},
            'signals_by_month': dict(sorted(per_month.items())),
            'history_share': {c: {'markets': listed[c], 'with_candles': with_hist[c],
                                  'share': _r(with_hist[c] / listed[c], 4) if listed[c] else None}
                              for c in CATEGORIES},
            'markets_with_candles': sum(with_hist.values()), 'markets': len(mk), 'dropped': drop}


def evaluate(markets: list[Market], cfg: dict, window, rules=None) -> tuple[list[dict], dict]:
    """Every rule's stats (with its control) and the secondaries."""
    index = hour_index(markets)
    grid, extra = [], {}
    for J, L in rules or [(J, L) for J in cfg['J'] for L in cfg['L']]:
        df, counts = signals(markets, J, L, cfg, window)
        if len(df):
            df = match_controls(df, markets, index, L, cfg)
        grid.append(rule_stats(df, counts, J, L, window))
        fade, fcounts = signals(markets, J, L, cfg, window, follow=False)
        extra[f'J={J},L={L}'] = {
            'tables': tables(df),
            'fade': {'trades': len(fade), 'events': int(fade['event'].nunique()) if len(fade) else 0,
                     'mean_pnl': _r(fade['pnl'].mean()) if len(fade) else None,
                     't_event': _t(fade['pnl'], fade['event']) if len(fade) > 1 else None}}
    return grid, extra


def select(grid: list[dict], min_trades: int) -> dict | None:
    ok = [g for g in grid if g['trades'] >= min_trades and g.get('t_event') is not None]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def dev_gate(sel: dict | None) -> tuple[bool, str]:
    """Whether the dev-selected rule may go to the holdout (the toml's develop bar)."""
    if sel is None:
        return False, 'no rule reached the minimum dev trades'
    c = sel.get('control') or {}
    fails = []
    if not (sel.get('mean_pnl') or 0) > 0:
        fails.append(f"dev net {100 * (sel.get('mean_pnl') or 0):+.2f}c per contract is not > 0")
    if not (sel.get('t_event') or 0) >= DEV_T:
        fails.append(f"event-clustered t {sel.get('t_event')} < {DEV_T}")
    if not (c.get('diff_mean') is not None and c['diff_mean'] > 0):
        fails.append(f"mean P&L does not beat the no-move control (difference {c.get('diff_mean')})")
    return (not fails), '; '.join(fails)


def verdict(hold: dict, cash: float | None, cfg: dict) -> tuple[str, str]:
    """The holdout bar fixed in the toml."""
    if hold.get('events', 0) < cfg['min_holdout_events']:
        return 'inconclusive', (f"The selected rule traded only {hold.get('events', 0)} holdout events "
                                f"(needs {cfg['min_holdout_events']}).")
    c = hold.get('control') or {}
    b = hold.get('bankroll') or {}
    ok = ((hold.get('mean_pnl') or 0) > 0 and (hold.get('t_event') or 0) >= HOLD_T_EVENT
          and (hold.get('t_date') or 0) >= HOLD_T and (hold.get('t_series') or 0) >= HOLD_T
          and (c.get('diff_mean') or 0) > 0 and (c.get('t_event') or 0) >= HOLD_T
          and cash is not None and b.get('cagr') is not None and b['cagr'] >= cash + CASH_SPREAD)
    if ok:
        return 'edge', 'The dev-selected rule clears the holdout bar after the stressed fee and 1c, against its control.'
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after the stressed fee and 1c.'


# ---------------------------------------------------------------- run

def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'J': g['J'], 'L': g['L']}, 'start': window[0], 'end': window[1],
                             'trades': g['trades'], 'events': g['events'], 'mean_pnl': g.get('mean_pnl'),
                             't_stat': g.get('t_event'), 't_date': g.get('t_date'), 't_series': g.get('t_series'),
                             'hit_rate': g.get('hit_rate'),
                             'control_diff': (g.get('control') or {}).get('diff_mean'),
                             'control_t': (g.get('control') or {}).get('t_event')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def _inputs(mk, candles, sample) -> dict:
    return {'markets': pd.DataFrame(mk), 'candles': json.dumps(candles, sort_keys=True), 'sample': sample}


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    mk, candles, sample = load(tuple(cfg['dev']), cfg)
    feas = feasibility(mk, candles, markets_from(mk, candles), cfg, cfg['dev'])
    markets = markets_from(mk, candles, set(feas['dropped']))
    grid, extra = evaluate(markets, cfg, cfg['dev'])
    append_trials(grid, cfg['dev'], at, _inputs(mk, candles, sample), provenance)
    sel = select(grid, cfg['min_dev_trades'])
    passed, why = dev_gate(sel)
    head = 'Development window only; the holdout has not been looked at. '
    if sel:
        c = sel['control']
        head += (f"Dev-selected rule: J={sel['J']:.2f}, L={sel['L']}h, {sel['trades']} trades / {sel['events']} "
                 f"events, {100 * sel['mean_pnl']:+.2f}c per contract (event t {sel['t_event']}, date t "
                 f"{sel['t_date']}, series t {sel['t_series']}); vs its no-move control {c['matched']} matched, "
                 f"difference {100 * (c['diff_mean'] or 0):+.2f}c (event t {c['t_event']}).")
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample},
           'feasibility': feas, 'rules': {'grid': grid, 'selected': sel, 'secondary': extra},
           'dev_gate': {'passed': passed, 'why': why}, 'summary': {'verdict_reason': head}, 'holdout': None}
    if not passed:  # nothing goes to the holdout: the experiment fails on dev and the holdout stays unread
        res['verdict'] = 'no edge'
        res['summary']['verdict_reason'] = f'FAIL on the development window, holdout not looked at: {why}. ' + head
    return res


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    sel = (res.get('rules') or {}).get('selected')
    if not sel or not (res.get('dev_gate') or {}).get('passed'):
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule passed the develop bar; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    mk, candles, sample = load(tuple(cfg['holdout']), cfg)
    markets = markets_from(mk, candles, set(res['feasibility']['dropped']))
    grid, extra = evaluate(markets, cfg, cfg['holdout'], rules=[(sel['J'], sel['L'])])
    hold = grid[0] | {'start': cfg['holdout'][0], 'end': cfg['holdout'][1],
                      'cagr': (grid[0].get('bankroll') or {}).get('cagr')}
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash, cfg)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'secondary': extra, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD,
                      'cash_reason': cash_err}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def _c(x) -> str:
    return '—' if x is None else f'{100 * x:+.2f}c'


def write_markdown(res: dict, path) -> None:
    d, f = res['sample']['dev'], res['feasibility']
    lines = ['# Kalshi event-market news drift (Hong & Stein 1999; Gil & Levitt 2007)', '',
             f"**{res['summary']['verdict_reason']}**", '',
             f"Data: Kalshi production public tape (settled markets, hourly candles; series categories read "
             f"{d['series_read_at']}). Dev window (entry time) {d['window'][0]}..{d['window'][1]}: "
             f"{d['series_in_categories']} series in the categories, {d['series_listed_markets']} settled markets "
             f"listed, {d['markets_prefiltered']} could enter ({d['events_prefiltered']} events), "
             f"{f['markets_with_candles']} with hourly history.", '',
             'Costs: entry at the ask + 1c (YES) or 1 - bid + 1c (NO) on the candle ending one hour after the '
             'signal, and the taker fee ceil(0.07 P (1-P)) to the cent for one contract. P&L per contract, held '
             'to settlement.', '',
             '## Feasibility (J = 0.10, L = 1; before any outcome)', '',
             '| category | signals | markets | with candles |', '|---|---:|---:|---:|']
    for c in CATEGORIES:
        h = f['history_share'][c]
        lines.append(f"| {c} | {f['signals_by_category'][c]} | {h['markets']} | {h['with_candles']} |")
    lines += ['', f"Dropped (< {MIN_CATEGORY_SIGNALS} signals): {', '.join(f['dropped']) or 'none'}.", '',
              'Signals by month: ' + ', '.join(f'{k} {v}' for k, v in f['signals_by_month'].items()), '',
              '## Rules on the development window (every row is a trial)', '',
              '| J | L (h) | trades | events | P&L/contract | t (event) | t (date) | t (series) | hit | price | '
              'control matched | vs control | t (vs control) | bankroll CAGR |',
              '|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for g in res['rules']['grid']:
        if 'mean_pnl' not in g:
            lines.append(f"| {g['J']:.2f} | {g['L']} | {g['trades']} | {g['events']} |" + ' — |' * 10)
            continue
        c, b = g['control'], g['bankroll']
        lines.append(f"| {g['J']:.2f} | {g['L']} | {g['trades']} | {g['events']} | {_c(g['mean_pnl'])} | "
                     f"{g['t_event']} | {g['t_date']} | {g['t_series']} | {g['hit_rate']:.1%} | {g['mean_price']:.2f} | "
                     f"{c['matched']} | {_c(c['diff_mean'])} | {c['t_event']} | {b['cagr']:+.1%} |")
    lines += ['', 'Funnel per rule (signals, no quote at entry, outside 15-85c, over the per-event cap, trades): ' +
              '; '.join(f"J={g['J']:.2f} L={g['L']}: {g['funnel']}" for g in res['rules']['grid']), '',
              '## Secondary (not trials)', '',
              '| rule | no 1c | t | exit at bid after 24 h | t | fade mirror trades | fade P&L | t |',
              '|---|---:|---:|---:|---:|---:|---:|---:|']
    for g in res['rules']['grid']:
        k = f"J={g['J']},L={g['L']}"
        fd = res['rules']['secondary'][k]['fade']
        lines.append(f"| {k} | {_c(g.get('no_haircut_mean_pnl'))} | {g.get('no_haircut_t_event')} | "
                     f"{_c(g.get('exit24_mean_pnl'))} | {g.get('exit24_t_event')} | {fd['trades']} | "
                     f"{_c(fd['mean_pnl'])} | {fd['t_event']} |")
    for k, sec in res['rules']['secondary'].items():
        lines += ['', f'### {k}: by category and by entry price', '',
                  '| group | trades | events | P&L/contract | t (event) | hit | price |', '|---|---:|---:|---:|---:|---:|---:|']
        for r in sec['tables']['by_category'] + sec['tables']['by_price']:
            name = r.get('category') or r.get('bucket')
            lines.append(f"| {name} | {r['trades']} | {r['events']} | {_c(r['mean_pnl'])} | {r['t_event']} | "
                         f"{r['hit_rate']:.1%} | {r['mean_price']:.2f} |")
    if res.get('holdout'):
        lines += ['', '## Holdout (one look)', '', json.dumps(res['holdout']['selected'], default=str)]
    lines += ['', '## Caveats', '',
              '- Candles carry no depth: the entry is the candle\'s closing ask (or bid) + 1c and capacity is 10% of '
              'that hour\'s traded volume, at most 100 contracts.',
              '- Candles are sparse: a quote exists only on an hour whose candle exists, so moves are measured '
              'between active hours only.',
              '- Fees use today\'s taker formula at 1 contract, rounded up to the cent, on every series.',
              '- Markets within an event are dependent: t is clustered by event, entry date and series.',
              '- Categories come from today\'s /series list; a series missing from it is not in the universe.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.kalshi_news_drift')
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule')
    ap.add_argument('--force', action='store_true', help='re-run a holdout look (recorded as contaminated)')
    ap.add_argument('--fetch', action='store_true', help='download and cache the dev window only; reads no outcome')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    if args.fetch:
        mk, candles, sample = load(tuple(cfg['dev']), cfg)
        print({**sample, 'markets_with_candles': sum(1 for v in candles.values() if v), 'requests': kalshi.STATS})
        return
    path = RESULTS / f'{STUDY}.json'
    if args.holdout:
        res = holdout(json.loads(path.read_text()), cfg, args.force)
    else:
        prev = json.loads(path.read_text()) if path.exists() else {}
        if prev.get('holdout'):
            raise SystemExit(f'{EXPERIMENT}: the holdout was already evaluated; a new dev run would re-select after it')
        res = develop(cfg)
        if prev.get('rules'):  # an earlier dev run stays on record; its trials stay appended
            res['previous_dev_runs'] = [*(prev.get('previous_dev_runs') or []),
                                        {k: prev.get(k) for k in ('developed_at', 'sample', 'rules')}]
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])
    for g in res['rules']['grid']:
        print({k: v for k, v in g.items() if k != 'funnel'})


if __name__ == '__main__':
    main()

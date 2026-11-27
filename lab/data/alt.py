"""Alternative data for the three-pillar score model (``lab.strategies.factor``).

* **News**: Benzinga headlines from the Alpaca historical news API (2015 onward),
  scored with VADER. Cached per symbol and month as gzip JSON.
* **Fundamentals**: SEC EDGAR XBRL company facts. Point-in-time by each fact's
  ``filed`` date, never its period end: a value filed on day F is usable from the
  first trading day strictly after F.
* **Split-adjusted closes** (not dividend-adjusted) and split events from Yahoo, so
  per-share fundamentals can be put on today's share basis. ``lab.data.loaders`` prices are
  total-return adjusted, which would inflate old earnings yields of dividend payers.

Everything lives under ``CACHE/alt``. The panel builders (``news_daily``,
``fundamentals_daily``) are pure functions of the cached files and are what the strategy
and the tests use. The one-off news, company-facts and Yahoo download helpers that filled
the cache for the three-pillar run (FAIL) were removed on 2026-11-24; git history keeps them.
"""
from __future__ import annotations

import gzip
import json
import threading
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from lab.data import filings
from lab.data import loaders as data

ALT = data.CACHE / 'alt'
CLOSE_HOUR = 16  # decision time: the official close, America/New_York
# Benzinga tags articles with the ticker of the day, so renamed companies need their
# former tickers (FB until 2022, PCLN until 2018, UTX until 2020, DWDP 2017-2019).
NEWS_ALIASES = {'META': ['FB'], 'BKNG': ['PCLN'], 'RTX': ['UTX'], 'DD': ['DWDP']}

# XBRL tags in priority order (first available wins for a given period).
TAGS = {
    'net_income': ['NetIncomeLoss', 'ProfitLoss', 'NetIncomeLossAvailableToCommonStockholdersBasic'],
    'revenue': ['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'SalesRevenueNet',
                'RevenueFromContractWithCustomerIncludingAssessedTax', 'SalesRevenueGoodsNet'],
    'cost_of_revenue': ['CostOfRevenue', 'CostOfGoodsAndServicesSold', 'CostOfGoodsSold',
                        'CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization'],
    'gross_profit': ['GrossProfit'],
    'ocf': ['NetCashProvidedByUsedInOperatingActivities',
            'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations'],
    'assets': ['Assets'],
}
FLOWS = ('net_income', 'revenue', 'cost_of_revenue', 'gross_profit', 'ocf')
FORMS = ('10-K', '10-Q', '10-K/A', '10-Q/A', '10-KT')
MAX_STALE_DAYS = 400  # a company that stops filing drops out of the fundamental pillar


# ------------------------------------------------------------------ small IO helpers

def _ns(times) -> np.ndarray:
    """Nanosecond integers regardless of the datetime unit pandas inferred."""
    return pd.DatetimeIndex(times).as_unit('ns').asi8


def _read_gz(path: Path):
    with gzip.open(path, 'rt') as f:
        return json.load(f)


def _write_gz(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    with gzip.open(tmp, 'wt') as f:
        json.dump(obj, f, separators=(',', ':'))
    tmp.replace(path)


def _http_json(url: str, headers: dict, retries: int = 5):
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                raw = r.read()
                if r.headers.get('Content-Encoding') == 'gzip':
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == retries - 1:
                raise
            time.sleep(2 * 2 ** attempt if e.code == 429 else 1.5 * 2 ** attempt)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * 2 ** attempt)


class _RateLimit:
    def __init__(self, per_second: float):
        self.gap, self.next, self.lock = 1 / per_second, 0.0, threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next - now)
            self.next = max(now, self.next) + self.gap
        if delay:
            time.sleep(delay)


# ------------------------------------------------------------------ news

def _news_path(symbol: str, month: str) -> Path:
    return ALT / 'news' / symbol.replace('/', '-') / f'{month}.json.gz'


def load_news(symbol: str) -> pd.DataFrame:
    """All cached headlines for one symbol (and its former tickers): time (UTC),
    n_symbols, sentiment."""
    rows = []
    for tick in [symbol] + NEWS_ALIASES.get(symbol, []):
        folder = ALT / 'news' / tick.replace('/', '-')
        rows += [r for p in sorted(folder.glob('*.json.gz')) for r in _read_gz(p)] if folder.exists() else []
    df = pd.DataFrame(rows, columns=['id', 't', 'n', 'h', 's'])
    df['t'] = pd.to_datetime(df['t'], utc=True)
    return df.drop_duplicates('id')


def decision_times(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """UTC timestamp of each trading day's decision time (16:00 New York)."""
    return (pd.DatetimeIndex(index).normalize() + pd.Timedelta(hours=CLOSE_HOUR)
            ).tz_localize('America/New_York').tz_convert('UTC')


def assign_to_decision(times: pd.Series, index: pd.DatetimeIndex) -> np.ndarray:
    """Row of the first trading day whose decision time is strictly after each
    timestamp. A headline at 16:00:00 exactly belongs to the next day. Returns
    len(index) for timestamps after the last decision time (unusable)."""
    cut = _ns(decision_times(index))
    return np.searchsorted(cut, _ns(pd.DatetimeIndex(times).tz_convert('UTC')), side='right')


def news_daily(articles: dict[str, pd.DataFrame], index: pd.DatetimeIndex,
               max_symbols: int = 3) -> dict[str, pd.DataFrame]:
    """Per decision day and symbol: number of company-specific headlines (tagged with at
    most `max_symbols` tickers; market wraps are dropped) and the sum of their VADER
    scores. A day's row only contains headlines published before its 16:00 ET close."""
    count = pd.DataFrame(0.0, index=index, columns=list(articles))
    total = count.copy()
    for sym, df in articles.items():
        df = df[df['n'] <= max_symbols]
        if df.empty:
            continue
        row = assign_to_decision(df['t'], index)
        ok = row < len(index)
        c = np.bincount(row[ok], minlength=len(index))
        s = np.bincount(row[ok], weights=df['s'].to_numpy()[ok], minlength=len(index))
        count[sym], total[sym] = c.astype(float), s
    return {'count': count, 'sentiment_sum': total}


# ------------------------------------------------------------------ SEC EDGAR

_SEC_LIMIT = _RateLimit(8.0)


def cik_map(refresh: bool = False) -> dict[str, int]:
    path = ALT / 'sec' / 'company_tickers.json.gz'
    if refresh or not path.exists():
        _SEC_LIMIT.wait()
        _write_gz(path, _http_json('https://www.sec.gov/files/company_tickers.json', filings.UA))
    raw = _read_gz(path)
    return {v['ticker'].upper(): int(v['cik_str']) for v in raw.values()}


def _facts_path(cik: int) -> Path:
    return ALT / 'sec' / 'facts' / f'CIK{cik:010d}.json.gz'


def _symbol_ciks() -> dict[str, list[int]]:
    path = ALT / 'sec' / 'symbols.json.gz'
    raw = _read_gz(path) if path.exists() else {}
    return {k: v if isinstance(v, list) else [v] for k, v in raw.items()}


def merge_facts(primary: dict, predecessors: list[dict]) -> dict:
    """Add predecessor facts filed strictly before the primary registrant's first filing."""
    firsts = [f['filed'] for tax in primary['facts'].values() for tag in tax.values()
              for unit in tag['units'].values() for f in unit]
    first = min(firsts) if firsts else '9999-12-31'
    out = json.loads(json.dumps(primary))
    for old in predecessors:
        for tax, tags in old['facts'].items():
            for tag, body in tags.items():
                for unit, rows in body['units'].items():
                    dest = out['facts'].setdefault(tax, {}).setdefault(tag, {'units': {}})['units']
                    dest.setdefault(unit, []).extend(r for r in rows if r['filed'] < first)
    return out


def load_facts(symbol: str) -> dict | None:
    ciks = _symbol_ciks().get(symbol)
    if not ciks or not _facts_path(ciks[0]).exists():
        return None
    older = [_read_gz(_facts_path(c)) for c in ciks[1:] if _facts_path(c).exists()]
    return merge_facts(_read_gz(_facts_path(ciks[0])), older)


def fact_table(facts: dict, tags: list[str], taxonomy: str = 'us-gaap', unit: str = 'USD') -> pd.DataFrame:
    """Long table of one concept: start, end, val, filed, form, prio (tag priority)."""
    rows = []
    for prio, tag in enumerate(tags):
        for f in facts.get('facts', {}).get(taxonomy, {}).get(tag, {}).get('units', {}).get(unit, []):
            if f.get('form') in FORMS or taxonomy == 'dei':
                rows.append((f.get('start'), f['end'], float(f['val']), f['filed'], f.get('accn'), prio))
    df = pd.DataFrame(rows, columns=['start', 'end', 'val', 'filed', 'accn', 'prio'])
    for col in ('start', 'end', 'filed'):
        df[col] = pd.to_datetime(df[col])
    return df


def _known(df: pd.DataFrame, asof: pd.Timestamp, keys: list[str]) -> pd.DataFrame:
    """Facts filed on or before `asof`; per period the best-priority tag, latest filing."""
    k = df[df['filed'] <= asof]
    return k.sort_values(['prio', 'filed'], ascending=[False, True]).drop_duplicates(keys, keep='last')


def ttm(df: pd.DataFrame, asof: pd.Timestamp) -> tuple[float, pd.Timestamp | None]:
    """Trailing-twelve-month value of a flow concept as known on `asof`, and its period end.

    Latest annual value if the latest period is a fiscal year; otherwise
    last fiscal year + current year-to-date - prior year-to-date. Falls back to the
    latest annual value (if it is recent) when the pieces are missing.
    """
    k = _known(df.dropna(subset=['start']), asof, ['start', 'end'])
    if k.empty:
        return np.nan, None
    k = k.assign(days=(k['end'] - k['start']).dt.days)
    k = k[(k['days'] >= 80) & (k['days'] <= 380)]
    if k.empty:
        return np.nan, None
    annual = k[k['days'] >= 340]
    end = k['end'].max()
    latest = k[k['end'] == end]
    if (latest['days'] >= 340).any():
        return float(latest.loc[latest['days'].idxmax(), 'val']), end
    ytd = latest.loc[latest['days'].idxmax()]
    fy = annual[(annual['end'] >= ytd['start'] - pd.Timedelta(days=10)) & (annual['end'] < ytd['start'])]
    prior = k[(k['end'] >= end - pd.Timedelta(days=380)) & (k['end'] <= end - pd.Timedelta(days=350))
              & ((k['days'] - ytd['days']).abs() <= 10)]
    if len(fy) and len(prior):
        return float(fy['val'].iloc[-1] + ytd['val'] - prior['val'].iloc[-1]), end
    if len(annual) and (asof - annual['end'].max()).days <= MAX_STALE_DAYS:
        last = annual[annual['end'] == annual['end'].max()]
        return float(last['val'].iloc[-1]), annual['end'].max()
    return np.nan, None


def instant(df: pd.DataFrame, asof: pd.Timestamp, lag_days: int = 0) -> tuple[float, pd.Timestamp | None]:
    """Latest balance-sheet value known on `asof`; with lag_days, the value about that many
    days before the latest period end (e.g. 365 for last year's total assets)."""
    k = _known(df, asof, ['end'])
    if k.empty:
        return np.nan, None
    end = k['end'].max()
    if lag_days:
        target = end - pd.Timedelta(days=lag_days)
        near = k[(k['end'] - target).abs() <= pd.Timedelta(days=20)]
        if near.empty:
            return np.nan, None
        row = near.loc[(near['end'] - target).abs().idxmin()]
        return float(row['val']), row['end']
    return float(k.loc[k['end'] == end, 'val'].iloc[-1]), end


def shares_outstanding(facts: dict, asof: pd.Timestamp) -> tuple[float, pd.Timestamp | None]:
    """Cover-page shares outstanding (all classes summed within one filing) known on
    `asof`, falling back to weighted diluted shares. Returns (shares, as-of date)."""
    best = (np.nan, None)
    dei = fact_table(facts, ['EntityCommonStockSharesOutstanding'], 'dei', 'shares')
    dei = dei[dei['filed'] <= asof]
    if len(dei):
        by = dei.groupby(['accn', 'end'], as_index=False).agg(val=('val', 'sum'), filed=('filed', 'max'))
        row = by.sort_values(['end', 'filed']).iloc[-1]
        best = (float(row['val']), row['end'])
    for tag in ('CommonStockSharesOutstanding', 'WeightedAverageNumberOfDilutedSharesOutstanding'):
        val, end = instant(fact_table(facts, [tag], 'us-gaap', 'shares'), asof)
        if end is not None and (best[1] is None or end > best[1] + pd.Timedelta(days=100)):
            best = (val, end)  # the preferred count is missing or stale (e.g. a predecessor's)
    if best[1] is not None and (asof - best[1]).days > MAX_STALE_DAYS:
        return np.nan, None
    return best


def fundamental_events(facts: dict) -> pd.DataFrame:
    """One row per filing date F with every quantity as known at the end of day F.

    Columns: net_income, gross_profit, ocf (TTM), assets, assets_lag (about a year
    earlier), shares, shares_date, period_end. Index: filed date.
    """
    tables = {name: fact_table(facts, tags) for name, tags in TAGS.items()}
    filed = sorted(set().union(*(set(t['filed']) for t in tables.values())))
    rows = []
    for F in filed:
        row = {'filed': F}
        ends = []
        for name in FLOWS:
            row[name], end = ttm(tables[name], F)
            ends.append(end)
        if np.isnan(row['gross_profit']):
            rev, rev_end = ttm(tables['revenue'], F)
            cogs, cogs_end = ttm(tables['cost_of_revenue'], F)
            if rev_end is not None and rev_end == cogs_end:
                row['gross_profit'] = rev - cogs
        row['assets'], a_end = instant(tables['assets'], F)
        row['assets_lag'], _ = instant(tables['assets'], F, lag_days=365)
        row['shares'], row['shares_date'] = shares_outstanding(facts, F)
        row['period_end'] = max([e for e in ends + [a_end] if e is not None], default=pd.NaT)
        rows.append(row)
    cols = ['net_income', 'revenue', 'cost_of_revenue', 'gross_profit', 'ocf', 'assets', 'assets_lag',
            'shares', 'shares_date', 'period_end']
    return pd.DataFrame(rows).set_index('filed')[cols] if rows else pd.DataFrame(columns=cols)


def fundamentals_daily(events: dict[str, pd.DataFrame], index: pd.DatetimeIndex,
                       splits: dict[str, pd.Series] | None = None) -> dict[str, pd.DataFrame]:
    """Daily panels of each fundamental field. A filing dated F becomes usable on the
    first trading day strictly after F (EDGAR dates are calendar dates and filings
    arrive after the close). Values older than MAX_STALE_DAYS are dropped.

    `splits` (symbol -> Series of split ratios by ex-date) puts share counts on
    today's basis: shares * product of ratios for splits after the share count date.
    """
    index = pd.DatetimeIndex(index)
    fields = ['net_income', 'gross_profit', 'ocf', 'assets', 'assets_lag', 'shares']
    out = {f: pd.DataFrame(np.nan, index=index, columns=list(events)) for f in fields}
    for sym, ev in events.items():
        if ev is None or ev.empty:
            continue
        ev = ev.copy()
        if splits and sym in splits and len(splits[sym]):
            s = splits[sym]
            ev['shares'] = [sh * float(s[s.index > d].prod()) if pd.notna(d) else sh
                            for sh, d in zip(ev['shares'], ev['shares_date'])]
        ev['row'] = np.searchsorted(_ns(index), _ns(ev.index), side='right')
        ev['filed'] = ev.index
        ev = ev[ev['row'] < len(index)].groupby('row').last()  # same-day filings: the last one
        if ev.empty:
            continue
        last_filed = pd.Series(pd.NaT, index=range(len(index)), dtype='datetime64[ns]')
        last_filed.loc[ev.index] = ev['filed'].to_numpy()
        fresh = ((pd.Series(index) - last_filed.ffill()).dt.days <= MAX_STALE_DAYS).to_numpy()
        for f in fields:
            col = pd.Series(np.nan, index=range(len(index)))
            col.loc[ev.index] = ev[f].astype(float).to_numpy()
            out[f][sym] = np.where(fresh, col.ffill().to_numpy(), np.nan)
    return out


# ------------------------------------------------------------------ Yahoo split-adjusted closes

def _yahoo_path(symbol: str) -> Path:
    return ALT / 'yahoo' / f'{symbol}.json.gz'


def _ny_day(ts) -> pd.DatetimeIndex:
    return pd.to_datetime(ts, unit='s', utc=True).tz_convert('America/New_York').normalize().tz_localize(None)


def load_yahoo(symbol: str) -> tuple[pd.Series, pd.Series]:
    """(split-adjusted close without dividend adjustment, split ratios by ex-date)."""
    path = _yahoo_path(symbol)
    if not path.exists():
        return pd.Series(dtype=float), pd.Series(dtype=float)
    raw = _read_gz(path)
    close = pd.Series(raw['close'], index=_ny_day(raw['t']), dtype=float).dropna()
    close = close[~close.index.duplicated(keep='last')]
    splits = pd.Series({_ny_day([s['date']])[0]: s['ratio'] for s in raw['splits']}, dtype=float).sort_index()
    return close, splits


@lru_cache(maxsize=4)
def _alt_cached(symbols: tuple[str, ...], index_key: tuple) -> dict:
    index = pd.DatetimeIndex(index_key)
    articles = {s: load_news(s) for s in symbols}
    events, splits, closes = {}, {}, {}
    for s in symbols:
        facts = load_facts(s)
        events[s] = fundamental_events(facts) if facts else None
        closes[s], splits[s] = load_yahoo(s)
    fund = fundamentals_daily(events, index, splits)
    fund['close_split_adj'] = pd.DataFrame(closes).reindex(index).reindex(columns=list(symbols))
    return {'news': news_daily(articles, index), 'fund': fund}


def load(symbols, index) -> dict:
    """News and fundamental panels aligned to `index` from the local cache (no network)."""
    return _alt_cached(tuple(symbols), tuple(pd.DatetimeIndex(index)))


def coverage(alt: dict, start: str, end: str | None = None) -> dict:
    """Share of symbol-days with any news in 20 days and with fundamentals, for reports."""
    n20 = alt['news']['count'].rolling(20, min_periods=1).sum().loc[start:end]
    f = alt['fund']['net_income'].loc[start:end]
    return {'news_20d': round(float((n20 > 0).mean().mean()), 3),
            'fundamentals': round(float(f.notna().mean().mean()), 3),
            'articles': int(alt['news']['count'].loc[start:end].sum().sum())}

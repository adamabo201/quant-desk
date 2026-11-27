"""Data for the earnings-drift study: a point-in-time S&P 500 universe that keeps delisted names, their Alpaca
prices, and earnings-release dates from SEC EDGAR (8-K item 2.02).

    python -m lab.research.studies.earnings_drift_data          # feasibility probe (coverage counts only, no returns)

Sources, all free:

* **Membership**: fja05680/sp500 on GitHub ("S&P 500 Historical Components & Changes (Updated).csv"), one row per
  change date with the tickers in the index that day, from Andreas Clenow's list (1996-2019) and Wikipedia's change
  log since. Tickers are as of each date. Its sha256 is recorded with every run.
* **Names**: Wikipedia's "List of S&P 500 companies" (current tickers with their SEC CIK) and "Historical components
  of the S&P 500" (removed ticker, company name, reason), used only to find the SEC registrant of a ticker that
  left the index.
* **CIK**: SEC ``company_tickers.json`` for tickers that still trade, Wikipedia's CIK column for current members,
  else the company name matched in SEC ``cik-lookup-data.txt``. A candidate CIK is accepted only if it filed a
  10-Q or 10-K while the ticker was in the index (a reused ticker fails that check).
* **Prices**: Alpaca daily bars (SIP, split and dividend adjusted, from 2016-01-01), queried with ``asof`` = the
  last day the ticker was in the index, so Alpaca maps the symbol to the entity of that date (renames and reused
  tickers). Yahoo is not used: it drops delisted symbols (checked 2026-10-14: CELG, RHT, TWX, XLNX, ATVI, TWTR
  all "No data found").
* **Earnings dates**: EDGAR submissions (``data.sec.gov/submissions``): every 8-K whose items include 2.02
  (Results of Operations and Financial Condition, required when results are announced), with its acceptance time.

Feasibility rule, written before the probe ran: the study is feasible only if (a) at least 95% of point-in-time
member-days from 2016-01-04 have an Alpaca bar, (b) at least 90% of the tickers that left the index and are not
served by Yahoo have Alpaca bars up to within 10 trading days of their exit, and (c) at least 90% of member-quarters
have an 8-K 2.02 event. The probe stores dates and counts only, never a price or a return.

Result (run 38606732792, ``lab/results/earnings_drift_feasibility.json``): the SEC side passes (735 of 747 tickers
resolved to a registrant; 94.6% of member-quarters have an 8-K 2.02), but prices were not checked: the runner's
``ALPACA_DATA_KEY``/``ALPACA_DATA_SECRET`` secrets are unset, and Alpaca is the only free source found for the 130
delisted names. Until they are set the study is not feasible and no experiment is pre-registered.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import itertools
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

from lab.core import fsio
from lab.research import registry
from lab.data import alt as da
from lab.data import filings
from lab.data import loaders as data

ROOT = data.CACHE / 'earnings_drift'
MEMBERS_URL = ('https://raw.githubusercontent.com/fja05680/sp500/master/'
               'S%26P%20500%20Historical%20Components%20%26%20Changes%20(Updated).csv')
WIKI_RAW = 'https://en.wikipedia.org/w/index.php?title={}&action=raw'
WIKI_CURRENT = 'List_of_S%26P_500_companies'
WIKI_HISTORY = 'Historical_components_of_the_S%26P_500'
CIK_LOOKUP = 'https://www.sec.gov/Archives/edgar/cik-lookup-data.txt'
PRICE_START = '2016-01-01'      # Alpaca's daily history starts here
UNIVERSE_FROM = '2015-12-01'    # members on or after this date are candidates
FEASIBILITY_JSON = registry.RESULTS / 'earnings_drift_feasibility.json'
NAME_DROP = {'INC', 'INCORPORATED', 'CORP', 'CORPORATION', 'CO', 'COMPANY', 'LTD', 'LIMITED', 'PLC', 'LLC', 'LP',
             'THE', 'NV', 'SA', 'AG', 'DE', 'NEW', 'HOLDINGS', 'HOLDING', 'GROUP', 'CL', 'A', 'CLASS', 'TRUST', 'REIT'}


# ---------------------------------------------------------------- small IO

def _get(url: str, headers: dict | None = None, retries: int = 4) -> bytes:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': filings.UA['User-Agent'], **(headers or {})})
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read()
                return gzip.decompress(raw) if r.headers.get('Content-Encoding') == 'gzip' else raw
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == retries - 1:
                raise
            time.sleep(2 * 2 ** attempt)
        except Exception:  # noqa: BLE001 - transient network errors
            if attempt == retries - 1:
                raise
            time.sleep(2 * 2 ** attempt)
    raise RuntimeError('unreachable')


def _cached(path: Path, fetch) -> bytes:
    if path.exists():
        return path.read_bytes()
    raw = fetch()
    fsio.write_atomic(path, raw, fsync=False)
    return raw


# ---------------------------------------------------------------- membership

def parse_members(text: str) -> list[tuple[pd.Timestamp, frozenset]]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        rows.append((pd.Timestamp(r['date']), frozenset(t.strip() for t in r['tickers'].split(',') if t.strip())))
    rows.sort(key=lambda x: x[0])
    return rows


def spans(rows: list[tuple[pd.Timestamp, frozenset]], since: str = UNIVERSE_FROM) -> dict[str, list[list]]:
    """ticker -> [[first_day, exit_day or None], ...]: in the index from first_day (a change date) until the change
    date exit_day on which it is no longer listed (None while still a member on the file's last row). Only spans
    that are open on or after ``since``."""
    out: dict[str, list[list]] = {}
    open_: dict[str, pd.Timestamp] = {}
    prev: frozenset = frozenset()
    for day, tickers in rows:
        for t in tickers - prev:
            open_[t] = day
        for t in prev - tickers:
            out.setdefault(t, []).append([open_.pop(t), day])
        prev = tickers
    for t, start in open_.items():
        out.setdefault(t, []).append([start, None])
    cut = pd.Timestamp(since)
    return {t: [s for s in ss if s[1] is None or s[1] > cut] for t, ss in out.items()
            if any(s[1] is None or s[1] > cut for s in ss)}


def membership() -> tuple[list[tuple[pd.Timestamp, frozenset]], str]:
    raw = _cached(ROOT / 'members.csv', lambda: _get(MEMBERS_URL))
    return parse_members(raw.decode('utf-8')), hashlib.sha256(raw).hexdigest()


def member_mask(rows: list[tuple[pd.Timestamp, frozenset]], days: pd.DatetimeIndex, tickers: list[str]) -> pd.DataFrame:
    """Boolean day x ticker frame: True when the ticker was in the index at that day's open (the last change row
    dated on or before the day)."""
    dates = pd.DatetimeIndex([d for d, _ in rows])
    pos = dates.searchsorted(days, side='right') - 1
    col = {t: i for i, t in enumerate(tickers)}
    out = np.zeros((len(days), len(tickers)), dtype=bool)
    for i, p in enumerate(pos):
        if p >= 0:
            for t in rows[p][1]:
                j = col.get(t)
                if j is not None:
                    out[i, j] = True
    return pd.DataFrame(out, index=days, columns=tickers)


# ---------------------------------------------------------------- names and CIKs

def _cells(block: str) -> list[str]:
    cells = []
    for line in block.split('\n'):
        line = line.strip()
        if line.startswith('||'):
            cells.append(line[2:].strip())
        elif line.startswith('|') and not line.startswith(('|-', '|}', '|+')):
            cells.extend(c.strip() for c in line[1:].split('||'))
    return cells


def _clean(cell: str) -> str:
    cell = re.sub(r'<ref[^>]*/>|<ref.*?</ref>', '', cell, flags=re.S)
    cell = re.sub(r'\{\{(?:Nyse|Nasdaq|NYSE|NASDAQ|Bats|Cboe)\w*\|([^}|]+)[^}]*\}\}', r'\1', cell)
    cell = re.sub(r'\[\[(?:[^]|]*\|)?([^]]*)\]\]', r'\1', cell)
    cell = re.sub(r'\{\{[^}]*\}\}', '', cell)
    return re.sub(r"'{2,}", '', cell).strip()


def parse_wiki_current(text: str) -> dict[str, dict]:
    """Current constituents: ticker -> {name, cik}."""
    body = text.split('id="constituents"', 1)[1].split('\n|}', 1)[0]
    out = {}
    for block in body.split('\n|-')[1:]:
        c = [_clean(x) for x in _cells(block)]
        if len(c) >= 7 and c[0]:
            cik = re.sub(r'\D', '', c[6])
            out[c[0].upper()] = {'name': c[1], 'cik': int(cik) if cik else None}
    return out


def parse_wiki_changes(text: str) -> list[dict]:
    """Change log rows: date, added (ticker, name), removed (ticker, name), reason. A row with fewer cells shares
    the date of the row above (rowspan)."""
    body = text.split('id="changes"', 1)[1].split('\n|}', 1)[0]
    out, last_date = [], None
    for block in body.split('\n|-')[1:]:
        c = [_clean(x) for x in _cells(block)]
        if not c:
            continue
        try:
            day = pd.Timestamp(c[0])
            c = c[1:]
            last_date = day
        except (ValueError, TypeError):
            day = last_date
        if day is None or len(c) < 4:
            continue
        out.append({'date': day, 'added': c[0].upper(), 'added_name': c[1], 'removed': c[2].upper(),
                    'removed_name': c[3], 'reason': c[4] if len(c) > 4 else ''})
    return out


def wiki() -> tuple[dict[str, dict], list[dict]]:
    cur = _cached(ROOT / 'wiki_current.txt', lambda: _get(WIKI_RAW.format(WIKI_CURRENT))).decode('utf-8')
    hist = _cached(ROOT / 'wiki_history.txt', lambda: _get(WIKI_RAW.format(WIKI_HISTORY))).decode('utf-8')
    return parse_wiki_current(cur), parse_wiki_changes(hist)


def norm_name(name: str) -> str:
    words = re.sub(r'[^A-Z0-9 ]', ' ', name.upper().replace('&', ' AND ')).split()
    return ' '.join(w for w in words if w not in NAME_DROP)


def cik_names() -> dict[str, set[int]]:
    """Normalised registrant name -> CIKs, from SEC cik-lookup-data.txt (every name a registrant has used)."""
    def fetch():
        da._SEC_LIMIT.wait()
        return _get(CIK_LOOKUP, {'Accept-Encoding': 'gzip'})
    raw = _cached(ROOT / 'cik-lookup-data.txt', fetch).decode('latin-1')
    out: dict[str, set[int]] = {}
    for line in raw.splitlines():
        m = re.match(r'^(.*):(\d{10}):\s*$', line)
        if m:
            out.setdefault(norm_name(m.group(1)), set()).add(int(m.group(2)))
    return out


def submissions(cik: int, since: str = UNIVERSE_FROM) -> pd.DataFrame:
    """Filings of one registrant from ``since``: form, filed (date), accepted (timestamp string), items. Reads the
    main submissions file and every older file whose range overlaps ``since``."""
    def one(name: str) -> dict:
        def fetch():
            da._SEC_LIMIT.wait()
            return gzip.compress(_get(f'https://data.sec.gov/submissions/{name}', {'Accept-Encoding': 'gzip'}))
        return json.loads(gzip.decompress(_cached(ROOT / 'submissions' / f'{name}.gz', fetch)))
    main = one(f'CIK{cik:010d}.json')
    parts = [main['filings']['recent']]
    for f in main['filings'].get('files', []):
        if f.get('filingTo', '9999') >= since:
            parts.append(one(f['name']))
    rows = []
    for p in parts:
        for form, filed, acc, items in zip(p.get('form', []), p.get('filingDate', []), p.get('acceptanceDateTime', []),
                                           p.get('items', [''] * len(p.get('form', [])))):
            if filed >= since:
                rows.append((form, filed, acc, items or ''))
    df = pd.DataFrame(rows, columns=['form', 'filed', 'accepted', 'items'])
    df['filed'] = pd.to_datetime(df['filed'])
    df.attrs['name'] = main.get('name')
    df.attrs['names'] = [main.get('name')] + [f.get('name') for f in main.get('formerNames') or []]
    df.attrs['tickers'] = main.get('tickers', [])
    return df.sort_values('accepted').reset_index(drop=True)


def _filed_in(sub: pd.DataFrame, ss: list[list], end: pd.Timestamp) -> int:
    """10-Q/10-K filings dated inside the ticker's membership spans (plus 120 days after an exit)."""
    n = 0
    for a, b in ss:
        hi = (b if b is not None else end) + pd.Timedelta(days=120)
        n += int(((sub['filed'] >= a) & (sub['filed'] <= hi) & sub['form'].isin(['10-Q', '10-K'])).sum())
    return n


def _same_name(a: str, sub_names: list[str]) -> bool:
    """The first normalised word of ``a`` equals that of the registrant's name or one of its former names."""
    first = (norm_name(a).split() or [''])[0]
    return bool(first) and any((norm_name(n).split() or [''])[0] == first for n in sub_names if n)


def resolve_cik(ticker: str, ss: list[list], sec_map: dict, wiki_cur: dict, removed_names: dict, names: dict,
                end: pd.Timestamp, successors: list[str] = ()) -> dict:
    """The SEC registrant behind a point-in-time ticker. Candidates in order: Wikipedia's CIK for a current member;
    the company's name (exact normalised match in cik-lookup-data); the registrant of a ticker that entered the
    index on the exit day (a rename, which Wikipedia's change log omits); the SEC ticker map (for a ticker that
    left, only when the registrant's current or former name matches the removed name, since tickers are reused);
    last a name prefix match. The first candidate with a 10-Q or 10-K filed during membership wins."""
    left = all(b is not None for _, b in ss)
    known = removed_names.get(ticker, [])
    cands: list[tuple[int, str]] = []
    if ticker in wiki_cur and wiki_cur[ticker].get('cik'):
        cands.append((wiki_cur[ticker]['cik'], 'wikipedia'))
    for nm in known:
        cands += [(c, 'name') for c in sorted(names.get(norm_name(nm), set()))]
    for s in successors:
        c = (wiki_cur.get(s) or {}).get('cik') or sec_map.get(s) or sec_map.get(s.replace('.', '-'))
        if c:
            cands.append((c, f'rename:{s}'))
    for key in (ticker, ticker.replace('.', '-'), ticker.replace('.', '')):
        if key in sec_map:
            cands.append((sec_map[key], 'sec-map'))
    def prefix():  # slow (a scan of every registrant name): only reached when the cheaper candidates failed
        for nm in known:
            n = norm_name(nm)
            if len(n) >= 4:
                yield from [(c, 'name-prefix') for k, cs in names.items() if k.startswith(n + ' ') for c in sorted(cs)][:8]

    seen = set()
    for cik, how in itertools.chain(cands, prefix()):
        if cik in seen:
            continue
        seen.add(cik)
        try:
            sub = submissions(cik)
        except Exception:  # noqa: BLE001 - a missing registrant is just a failed candidate
            continue
        if how == 'sec-map' and left and known:
            reg_tickers = {t.upper() for t in sub.attrs.get('tickers', [])}
            if ticker.upper() not in reg_tickers and not _same_name(known[0], sub.attrs.get('names', [])):
                continue
        if _filed_in(sub, ss, end) > 0:
            return {'cik': cik, 'how': how, 'sec_name': sub.attrs.get('name')}
    return {'cik': None, 'how': 'unresolved', 'tried': len(seen)}


def earnings_events(sub: pd.DataFrame) -> pd.DataFrame:
    """8-K filings (8-K/A excluded) with item 2.02, one per 20 calendar days (the first), with the acceptance time
    as New York wall time. EDGAR's acceptanceDateTime is UTC: run 38606732792's hour histogram of 21,100 releases
    peaks at 20-21h and 10-12h UTC, i.e. 16-17h and 6-8h in New York, the usual release times."""
    x = sub[(sub['form'] == '8-K') & sub['items'].str.contains(r'(?:^|,)\s*2\.02', regex=True)].copy()
    x['accepted'] = (pd.to_datetime(x['accepted'].str.replace('Z', '', regex=False).str[:19]).dt.tz_localize('UTC')
                     .dt.tz_convert('America/New_York').dt.tz_localize(None))
    keep, last = [], None
    for i, t in zip(x.index, x['accepted']):
        if last is None or (t - last).days >= 20:
            keep.append(i)
            last = t
    return x.loc[keep, ['filed', 'accepted', 'items']].reset_index(drop=True)


# ---------------------------------------------------------------- prices

def alpaca_bars(symbol: str, asof: str, start: str = PRICE_START, end: str | None = None) -> pd.DataFrame:
    """Daily bars (split and dividend adjusted, SIP; IEX if SIP is refused) for the entity ``symbol`` named on
    ``asof``. Cached per (symbol, asof, end)."""
    from lab.trading import safety
    tag = f'{symbol}_{asof}_{end or "open"}'.replace('/', '-')
    path = ROOT / 'bars' / f'{tag}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    keys = safety.market_data_keys()
    if not keys:
        raise SystemExit('no Alpaca market-data keys (ALPACA_DATA_KEY/SECRET); run on the research runner')
    head = {'APCA-API-KEY-ID': keys[0], 'APCA-API-SECRET-KEY': keys[1]}
    rows, token, feed = [], None, os.environ.get('EARNINGS_DRIFT_FEED', 'sip')
    while True:
        q = {'symbols': symbol, 'timeframe': '1Day', 'start': start, 'adjustment': 'all', 'feed': feed,
             'asof': asof, 'limit': 10000, **({'end': end} if end else {}), **({'page_token': token} if token else {})}
        try:
            body = json.loads(_get('https://data.alpaca.markets/v2/stocks/bars?' + urllib.parse.urlencode(q), head))
        except urllib.error.HTTPError as e:
            if e.code in (403, 422) and feed == 'sip':
                feed, rows, token = 'iex', [], None
                continue
            raise
        rows += (body.get('bars') or {}).get(symbol, [])
        token = body.get('next_page_token')
        if not token:
            break
        time.sleep(0.3)
    df = pd.DataFrame(rows, columns=['t', 'o', 'h', 'l', 'c', 'v']).rename(
        columns={'o': 'open', 'h': 'high', 'l': 'low', 'c': 'close', 'v': 'volume'})
    df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_convert('America/New_York').dt.normalize().dt.tz_localize(None)
    df = df.astype(float)
    df.attrs['feed'] = feed
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)
    time.sleep(0.3)  # Alpaca free plan: 200 requests a minute
    return df


# ---------------------------------------------------------------- universe

def build_universe(end: pd.Timestamp, log=lambda m: print(m, flush=True)) -> dict:
    """Every ticker in the index on or after UNIVERSE_FROM, its spans, registrant and Alpaca asof date."""
    rows, sha = membership()
    sp = spans(rows)
    wiki_cur, changes = wiki()
    removed_names: dict[str, list[str]] = {}
    for ch in changes:
        if ch['removed']:
            removed_names.setdefault(ch['removed'], []).append(ch['removed_name'])
    for t, v in wiki_cur.items():
        removed_names.setdefault(t, []).append(v['name'])
    sec_map = da.cik_map()
    names = cik_names()
    entered: dict[pd.Timestamp, list[str]] = {}
    prev: frozenset = frozenset()
    for day, tickers in rows:
        entered[day] = sorted(tickers - prev)
        prev = tickers
    out = {}
    for i, t in enumerate(sorted(sp)):
        ss = sp[t]
        succ = [s for _, b in ss if b is not None for s in entered.get(b, [])]
        last_in = max((b if b is not None else end) for _, b in ss)
        asof = str((last_in - pd.Timedelta(days=1)).date()) if any(b is not None and b == last_in for _, b in ss) \
            else str(end.date())
        res = resolve_cik(t, ss, sec_map, wiki_cur, removed_names, names, end, succ)
        out[t] = {'spans': [[str(a.date()), None if b is None else str(b.date())] for a, b in ss], 'asof': asof,
                  'names': removed_names.get(t, []), **res}
        if i % 50 == 0:
            log(f'  universe {i}/{len(sp)}')
    return {'members_sha256': sha, 'members_last_row': str(rows[-1][0].date()), 'tickers': out,
            'removals': [{**c, 'date': str(c['date'].date())} for c in changes if c['date'] >= pd.Timestamp(UNIVERSE_FROM)]}


# ---------------------------------------------------------------- feasibility probe

def _annotate(level: str, msg: str) -> None:
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print(f'::{level}::' + msg.replace('\n', ' ')[:3900], flush=True)


def probe() -> dict:
    t0 = time.time()
    end = pd.Timestamp.today().normalize() - pd.Timedelta(days=3)
    spy_days = pd.DatetimeIndex(data.bars('SPY').index)
    from lab.trading import safety
    have_keys = safety.market_data_keys() is not None  # without them the SEC side is still checked
    uni = build_universe(end)
    rows, _ = membership()
    tick = uni['tickers']
    yahoo_missing = set(YAHOO_MISSING_2026_10_14)
    report, feeds = {}, {}
    member_days = covered_days = 0
    exits_ok = exits_n = 0
    quarters = quarters_hit = 0
    hours: dict[int, int] = {}
    for t, info in sorted(tick.items()):
        rec = {'cik': info.get('cik'), 'how': info.get('how')}
        try:
            if not have_keys:
                raise RuntimeError('prices not checked: no Alpaca market-data keys on this runner')
            bars = alpaca_bars(t, info['asof'])
            feeds[bars.attrs.get('feed', '?')] = feeds.get(bars.attrs.get('feed', '?'), 0) + 1
            have = pd.DatetimeIndex(bars.index)
        except Exception as e:  # noqa: BLE001 - coverage counts the failure
            rec['bars_error'] = str(e)[:120]
            have = pd.DatetimeIndex([])
        rec['bars_first'] = str(have.min().date()) if len(have) else None
        rec['bars_last'] = str(have.max().date()) if len(have) else None
        days_in = pd.DatetimeIndex([])
        for a, b in info['spans']:
            lo = max(pd.Timestamp(a), pd.Timestamp('2016-01-04'))
            hi = pd.Timestamp(b) - pd.Timedelta(days=1) if b else end
            if hi >= lo:
                days_in = days_in.union(pd.bdate_range(lo, hi))
        days_in = days_in[days_in.isin(spy_days)]
        member_days += len(days_in)
        covered_days += int(days_in.isin(have).sum())
        rec['member_days'] = len(days_in)
        rec['covered_days'] = int(days_in.isin(have).sum())
        exits = [pd.Timestamp(b) for _, b in info['spans'] if b]
        if t in yahoo_missing and exits:
            ex = max(exits)
            if ex >= pd.Timestamp('2016-02-01'):
                exits_n += 1
                gap = int(((spy_days > have.max()) & (spy_days < ex)).sum()) if len(have) else 10 ** 6
                rec['days_short_of_exit'] = gap
                exits_ok += gap <= 10
        if info.get('cik'):
            ev = earnings_events(submissions(info['cik']))
            for h in ev['accepted'].dt.hour:
                hours[int(h)] = hours.get(int(h), 0) + 1
            qs = sorted({(d.year, (d.month - 1) // 3) for d in days_in})
            evq = {(d.year, (d.month - 1) // 3) for d in ev['accepted']}
            quarters += len(qs)
            quarters_hit += sum(q in evq for q in qs)
            rec['events'] = len(ev)
        report[t] = rec
    a = covered_days / max(member_days, 1)
    b = exits_ok / max(exits_n, 1)
    c = quarters_hit / max(quarters, 1)
    feasible = have_keys and a >= 0.95 and b >= 0.90 and c >= 0.90
    unresolved = sorted(t for t, i in tick.items() if not i.get('cik'))
    no_bars = sorted(t for t, r in report.items() if not r.get('bars_last'))
    out = {'run_at': pd.Timestamp.now('UTC').isoformat(timespec='seconds'), 'feasible': feasible,
           'prices_checked': have_keys, 'rule': '(a) member-day price coverage >= 95%, (b) delisted names priced to within 10 trading days of exit '
                   '>= 90%, (c) member-quarters with an 8-K 2.02 >= 90%',
           'member_day_coverage': round(a, 4), 'delisted_priced_to_exit': [exits_ok, exits_n, round(b, 4)],
           'quarter_event_coverage': [quarters_hit, quarters, round(c, 4)], 'tickers': len(tick),
           'unresolved_cik': unresolved, 'no_bars': no_bars, 'feeds': feeds,
           'acceptance_hour_histogram': dict(sorted(hours.items())),
           'members_sha256': uni['members_sha256'], 'members_last_row': uni['members_last_row'],
           'note': 'dates and counts only; no price level or return was computed or stored',
           'universe': {t: {**{k: v for k, v in tick[t].items() if k != 'tried'}, **report[t]} for t in sorted(tick)},
           'runtime_seconds': round(time.time() - t0)}
    FEASIBILITY_JSON.write_text(json.dumps(out, indent=1, default=str) + '\n')
    line = (f"earnings-drift feasibility: {'FEASIBLE' if feasible else 'NOT FEASIBLE'}{'' if have_keys else ' (prices blocked: no Alpaca keys)'}; tickers {len(tick)}; "
            f"member-day coverage {a:.1%}; delisted priced to exit {exits_ok}/{exits_n}; quarters with 8-K 2.02 "
            f"{quarters_hit}/{quarters} ({c:.1%}); unresolved CIK {len(unresolved)} {' '.join(unresolved[:30])}; "
            f"no bars {len(no_bars)} {' '.join(no_bars[:30])}; feeds {feeds}; accept hours {dict(sorted(hours.items()))}")
    print(line)
    _annotate('notice', line)
    return out


# The 130 tickers in the index since 2016 that Yahoo did not serve on 2026-10-14 (checked from the desk's cloud
# session against query1.finance.yahoo.com/v8/finance/chart, range=5d).
YAHOO_MISSING_2026_10_14 = (
    'AABA ABC ABMD ADS AET AGN ALXN ANDV ANSS ANTM ARG ARNC ATVI BCR BHGE BK BLL BRCM BXLT CA CBS CCE CDAY CELG CERN '
    'CHK CMA COG COL CPGX CTL CTLT CTRA CTXS CVC CXO DAY DFS DISCA DISCK DISH DNB DO DRE DWDP ENDP ESRX ESV ETFC EVHC '
    'FBHS FI FL FLIR FLT FRC FTR GAS GGP GMCR GPS HAR HBI HCP HES HFC HOLX HOT HRS IPG JEC JNPR JWN K KORS KSU LLL LLTC '
    'LM LVLT MJN MMC MNK MON MRO MXIM MYL NBL NLOK NLSN PBCT PCP PDCO PEAK PKI PX PXD RAI RE RHT RTN SATS SCG SEE SIVB '
    'SNI SRCL STJ SWN SYMC TGNA TIF TMK TSS TWC TWTR TWX UTX VAR VIAB VIAC WBA WCG WFM WLTW WRK WYND XEC XL XLNX').split()

if __name__ == '__main__':
    try:
        probe()
    except SystemExit as e:
        if e.code not in (None, 0):
            _annotate('error', str(e.code))
        raise

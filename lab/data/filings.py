"""SEC EDGAR filings (free, official, tier 1): what a company filed, in words, so a mover with no causal headline still
gets its cause when the cause is a filing (an 8-K with results, an offering, an activist stake).

* ``recent(symbol, days)``: the company's filings of the last ``days`` that can move a price (``FORMS``), newest first.
* ``for_move(symbol, start, end)``: the first such filing accepted inside a move's window (``lab.desk.intel.move_window``).
* ``/api/filings?symbols=HOOD,ARM&days=7`` serves ``recent`` for the desk analyst (``docs/product/analyst-playbook.md``).

Source: ``data.sec.gov/submissions/CIK##########.json`` (``filings.recent``: parallel arrays of form, filingDate,
acceptanceDateTime, accessionNumber, primaryDocument, items) and ``www.sec.gov/files/company_tickers.json`` for the
ticker's CIK. SEC asks for a User-Agent naming the caller and at most 10 requests a second; reads are cached
(``TTL``). EDGAR stamps ``acceptanceDateTime`` in Eastern time although it ends in "Z", so it is read as New York time.
A failure is reported, never raised into a caller.
"""
from __future__ import annotations

import gzip
import json
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from lab.desk.sentiment import loads as enabled  # noqa: F401  reads call EDGAR only in the served process

NY = ZoneInfo('America/New_York')
UA = {'User-Agent': 'research-desk owner@example.com', 'Accept-Encoding': 'gzip', 'Accept': 'application/json'}
TICKERS = 'https://www.sec.gov/files/company_tickers.json'
SUBMISSIONS = 'https://data.sec.gov/submissions/CIK{cik:010d}.json'
ARCHIVE = 'https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}'
TIMEOUT = 10
TTL = {'tickers': 24 * 3600, 'submissions': 15 * 60}
MAX_SYMBOLS = 12
MAX_DAYS = 30
_CACHE: dict = {}
_LOCK = threading.Lock()

# 8-K items that can move a price, in words (9.01, the exhibit list, says nothing on its own)
ITEMS = {'1.01': 'signed a material agreement', '1.02': 'ended a material agreement', '1.03': 'bankruptcy or receivership',
         '1.05': 'a material cybersecurity incident', '2.01': 'completed an acquisition or sale',
         '2.02': 'results of operations', '2.03': 'took on a material obligation', '2.05': 'exit or restructuring costs',
         '2.06': 'a material impairment', '3.01': 'a delisting notice or listing rule failure',
         '3.02': 'unregistered sale of shares', '4.01': 'changed auditor', '4.02': 'past financials no longer reliable',
         '5.01': 'change in control', '5.02': 'an executive or director change', '5.07': 'shareholder vote results',
         '7.01': 'a Regulation FD disclosure', '8.01': 'other material events'}
# forms that can move a price, in words; an 8-K or 6-K is described by its items
FORMS = {'8-K': 'current report', '6-K': 'foreign issuer report', '10-Q': 'quarterly report', '10-K': 'annual report',
         '20-F': 'annual report', '40-F': 'annual report', 'S-1': 'registered a share offering',
         'S-3': 'shelf registration for an offering', 'F-1': 'registered a share offering',
         'F-3': 'shelf registration for an offering', '424B': 'offering prospectus', '425': 'merger communication',
         'SC 13D': 'an activist stake over 5%', 'SCHEDULE 13D': 'an activist stake over 5%',
         'SC TO-T': 'a tender offer', 'SC 14D9': 'response to a tender offer'}


def _get(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT) as r:
        raw = r.read()
        return json.loads(gzip.decompress(raw) if r.headers.get('Content-Encoding') == 'gzip' else raw)


def _cached(k, ttl: float, fn):
    with _LOCK:
        hit = _CACHE.get(k)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _LOCK:
        _CACHE[k] = (time.time(), value)
    return value


def ciks(body) -> dict[str, int]:
    """{TICKER: CIK} from company_tickers.json ({"0": {"cik_str", "ticker", "title"}, ...})."""
    out = {}
    for v in (body or {}).values() if isinstance(body, dict) else []:
        try:
            out.setdefault(str(v['ticker']).upper(), int(v['cik_str']))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def form_key(form: str) -> str | None:
    """The ``FORMS`` key a form belongs to (amendments and 424B2..424B7 included), or None when it cannot move a price."""
    f = str(form or '').upper().removesuffix('/A')
    if f.startswith('424B'):
        return '424B'
    return f if f in FORMS else None


def describe(form: str, items: str) -> str:
    """A filing in words: an 8-K by its items ('8-K: results of operations; an executive or director change')."""
    key = form_key(form)
    words = [ITEMS[i.strip()] for i in str(items or '').split(',') if i.strip() in ITEMS]
    if key in ('8-K', '6-K') and words:
        return f"{form}: {'; '.join(words)}"
    return f'{form}: {FORMS.get(key, form)}'


def accepted(stamp) -> datetime | None:
    """EDGAR's acceptanceDateTime ('2026-10-13T16:05:12.000Z', Eastern time despite the Z) as an aware UTC time."""
    try:
        t = datetime.fromisoformat(str(stamp)[:19])
    except ValueError:
        return None
    return t.replace(tzinfo=NY).astimezone(timezone.utc)


def parse(body, cik: int) -> list[dict]:
    """Price-moving filings in a submissions body, newest first: {form, what, filed, accepted, url}."""
    r = ((body or {}).get('filings') or {}).get('recent') or {} if isinstance(body, dict) else {}
    cols = ('form', 'filingDate', 'acceptanceDateTime', 'accessionNumber', 'primaryDocument', 'items')
    n = min((len(r.get(c) or []) for c in cols[:5]), default=0)
    out = []
    for i in range(n):
        form = r['form'][i]
        items = (r.get('items') or [''] * n)[i] if i < len(r.get('items') or []) else ''
        t = accepted(r['acceptanceDateTime'][i])
        if not form_key(form) or t is None:
            continue
        if form_key(form) in ('8-K', '6-K') and items and not any(x.strip() in ITEMS for x in str(items).split(',')):
            continue  # an 8-K with only exhibits or immaterial items
        acc = str(r['accessionNumber'][i])
        out.append({'form': form, 'what': describe(form, items), 'filed': r['filingDate'][i],
                    'accepted': t.isoformat(timespec='minutes'),
                    'url': ARCHIVE.format(cik=cik, acc=acc.replace('-', ''), doc=r['primaryDocument'][i])})
    return sorted(out, key=lambda f: f['accepted'], reverse=True)


def _filings(symbol: str) -> list[dict] | None:
    """All recent price-moving filings of ``symbol`` (None for a ticker EDGAR does not list: an ETF, a coin)."""
    cik = _cached('tickers', TTL['tickers'], lambda: ciks(_get(TICKERS))).get(symbol.upper().replace('.', '-'))
    if cik is None:
        return None
    return _cached(('sub', cik), TTL['submissions'], lambda: parse(_get(SUBMISSIONS.format(cik=cik)), cik))


def for_move(symbol: str, start: datetime, end: datetime) -> dict | None:
    """The newest price-moving filing of ``symbol`` accepted inside [start, end] (a move's window), or None. Raises on
    a failed read, so a caller can stop asking for the rest of its cycle."""
    for f in _filings(symbol) or []:
        if start <= datetime.fromisoformat(f['accepted']) <= end:
            return {**f, 'source': 'SEC EDGAR', 'tier': 1}
    return None


def recent(symbols: str, days: int | None = 7) -> dict:
    """GET /api/filings: each symbol's price-moving filings of the last ``days`` (at most ``MAX_DAYS``), newest first;
    a symbol EDGAR does not list (an ETF, a coin) is under ``not_listed``."""
    wanted = sorted({s.strip().upper() for s in (symbols or '').split(',') if s.strip()})[:MAX_SYMBOLS]
    days = max(1, min(int(days or 7), MAX_DAYS))
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='minutes')
    out = {'source': 'SEC EDGAR', 'tier': 1, 'days': days, 'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
           'status': 'ok', 'filings': {}, 'not_listed': []}
    for s in wanted:
        try:
            rows = _filings(s)
        except Exception as e:
            code = getattr(e, 'code', None)
            return {**out, 'status': 'error', 'error': f'{type(e).__name__}' + (f' {code}' if code else '')}
        if rows is None:
            out['not_listed'].append(s)
        else:
            out['filings'][s] = [f for f in rows if f['accepted'] >= since][:10]
    return out

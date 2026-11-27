"""The rated universe (#2478): every S&P 500 name, plus the large and liquid rest of the US market.

``python -m lab.ratings.universe --refresh`` rebuilds ``universe.csv`` from two free public files:

- the SPDR S&P 500 ETF (SPY) daily holdings workbook from State Street: S&P 500 membership;
- the Nasdaq stock screener download: market cap, sector and country for every US-listed stock.

A name outside the S&P 500 joins when it is common equity (``NOT_COMMON``), its company is US-domiciled, its market cap is at least ``MIN_MARKET_CAP`` and its
20-day average dollar volume (from ``lab.data.loaders.bars``) is at least ``MIN_DOLLAR_VOLUME``. Every US company that
large is a Russell 1000 member (the index's cut-off is far lower), so this stands in for "Russell 1000 above the
floors" without the iShares IWB file, which refuses automated downloads. ETFs are not rated; crypto is
``lab.ratings.crypto``.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Iterable

from lab.paths import RATINGS

CSV_PATH = RATINGS / 'universe.csv'
SPY_URL = 'https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx'
SCREENER_URL = 'https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true'
MIN_MARKET_CAP = 10e9
MIN_DOLLAR_VOLUME = 50e6
VOLUME_DAYS = 20
FIELDS = ('symbol', 'name', 'sector', 'sector_etf', 'source', 'market_cap_usd', 'dollar_volume_20d', 'as_of')
TICKER = re.compile(r'^[A-Z]{1,5}(\.[A-Z])?$')  # a listed common share; cash lines, futures and odd codes fail it
# not a company's common equity, though the screener lists it at the issuer's market cap (GOOGM, METAM, STRC) or as
# US-domiciled (ADRs such as SE and TME; partnership units such as MPLX)
NOT_COMMON = re.compile(r'preferred|depositary|\bunits?\b|limited partner|\bnotes?\b|\bwarrants?\b|\brights\b', re.I)
# Nasdaq's screener sectors and the SPDR sector ETF a name is measured against; unknown sectors use SPY
SECTOR_ETF = {'Technology': 'XLK', 'Finance': 'XLF', 'Health Care': 'XLV', 'Consumer Discretionary': 'XLY',
              'Consumer Staples': 'XLP', 'Energy': 'XLE', 'Industrials': 'XLI', 'Basic Materials': 'XLB',
              'Utilities': 'XLU', 'Real Estate': 'XLRE', 'Telecommunications': 'XLC'}


def ticker(raw: str) -> str:
    """One spelling for a share class: ``BRK/B`` (Nasdaq) and ``BRK.B`` (SPY, Alpaca) both become ``BRK.B``."""
    return raw.strip().upper().replace('/', '.').replace('-', '.')


def _cells(sheet: str, strings: list[str]) -> list[list[str]]:
    rows = []
    for row in re.findall(r'<row[^>]*>(.*?)</row>', sheet, re.S):
        cells = []
        for attrs, body in re.findall(r'<c([^>]*?)(?:/>|>(.*?)</c>)', row, re.S):
            value = re.search(r'<v>([^<]*)</v>', body or '')
            text = value.group(1) if value else ''
            if 't="s"' in attrs and text:
                text = strings[int(text)]
            col = re.search(r'r="([A-Z]+)\d+"', attrs).group(1)
            index = sum((ord(ch) - 64) * 26 ** i for i, ch in enumerate(reversed(col))) - 1
            cells.extend([''] * (index - len(cells)))
            cells.append(text)
        rows.append(cells)
    return rows


def parse_spy(xlsx: bytes) -> tuple[str, list[dict]]:
    """(as-of date, holdings) from SPY's holdings workbook: each holding is ``{symbol, name}``; cash and other lines
    that are not a listed share are dropped. Standard library only (an xlsx is zipped XML)."""
    book = zipfile.ZipFile(io.BytesIO(xlsx))
    shared = re.findall(r'<si>(.*?)</si>', book.read('xl/sharedStrings.xml').decode('utf-8'), re.S)
    strings = [''.join(re.findall(r'<t[^>]*>([^<]*)</t>', s)).replace('&amp;', '&') for s in shared]
    rows = _cells(book.read('xl/worksheets/sheet1.xml').decode('utf-8'), strings)
    as_of = ''
    for cells in rows:
        for cell in cells:
            found = re.match(r'As of (\d{1,2}-[A-Za-z]{3}-\d{4})', cell)
            if found:
                as_of = datetime.strptime(found.group(1), '%d-%b-%Y').date().isoformat()
    header = next(i for i, cells in enumerate(rows) if 'Ticker' in cells and 'Name' in cells)
    names, tickers = rows[header].index('Name'), rows[header].index('Ticker')
    held = []
    for cells in rows[header + 1:]:
        if len(cells) <= max(names, tickers):
            continue
        symbol = ticker(cells[tickers])
        if TICKER.match(symbol):
            held.append({'symbol': symbol, 'name': cells[names].strip()})
    if not as_of or len(held) < 450:
        raise ValueError(f'SPY holdings look wrong: as_of={as_of!r}, {len(held)} holdings')
    return as_of, held


def parse_screener(body: str | bytes) -> list[dict]:
    """The Nasdaq screener download as ``{symbol, name, sector, country, market_cap}`` rows (cap 0 when blank)."""
    out = []
    for row in json.loads(body)['data']['rows']:
        try:
            cap = float(row.get('marketCap') or 0)
        except ValueError:
            cap = 0.0
        out.append({'symbol': ticker(row['symbol']), 'name': (row.get('name') or '').strip(),
                    'sector': (row.get('sector') or '').strip(), 'country': (row.get('country') or '').strip(),
                    'market_cap': cap})
    return out


def dollar_volume(frame, days: int = VOLUME_DAYS) -> float:
    """Average close x volume over the last ``days`` bars of a ``lab.data.loaders.bars`` frame."""
    tail = frame.tail(days)
    return float((tail['close'] * tail['volume']).mean()) if len(tail) else 0.0


def build(spy: Iterable[dict], screener: Iterable[dict], volume: Callable[[str], float], as_of: str) -> list[dict]:
    """The universe rows: every SPY holding (``source`` sp500), then each US-domiciled screener name at or above both
    floors (``source`` large-us), sorted by symbol. ``volume(symbol)`` is the 20-day dollar volume; it is asked only
    for names that pass the cap floor, so a refresh downloads bars for a few hundred names, not thousands."""
    facts = {r['symbol']: r for r in screener}
    rows = {}
    for held in spy:
        fact = facts.get(held['symbol'], {})
        rows[held['symbol']] = {'symbol': held['symbol'], 'name': fact.get('name') or held['name'],
                                'sector': fact.get('sector', ''), 'source': 'sp500',
                                'market_cap_usd': fact.get('market_cap') or '', 'dollar_volume_20d': ''}
    for fact in facts.values():
        if (fact['symbol'] in rows or fact['country'] != 'United States' or fact['market_cap'] < MIN_MARKET_CAP
                or not TICKER.match(fact['symbol']) or NOT_COMMON.search(fact['name'])):
            continue
        dv = volume(fact['symbol'])
        if dv >= MIN_DOLLAR_VOLUME:
            rows[fact['symbol']] = {'symbol': fact['symbol'], 'name': fact['name'], 'sector': fact['sector'],
                                    'source': 'large-us', 'market_cap_usd': fact['market_cap'],
                                    'dollar_volume_20d': round(dv)}
    for row in rows.values():
        row['sector_etf'] = SECTOR_ETF.get(row['sector'], 'SPY')
        row['as_of'] = as_of
        if row['market_cap_usd'] != '':
            row['market_cap_usd'] = round(row['market_cap_usd'])
    return [rows[s] for s in sorted(rows)]


def write(rows: list[dict], path: Path = CSV_PATH) -> None:
    with open(path, 'w', newline='', encoding='utf-8') as out:
        writer = csv.DictWriter(out, fieldnames=FIELDS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def load(path: Path = CSV_PATH) -> list[dict]:
    """The committed universe, one dict per name (values as strings, as written)."""
    with open(path, newline='', encoding='utf-8') as src:
        return list(csv.DictReader(src))


def refresh(today: date | None = None) -> list[dict]:
    """Download both files and the needed bars, rebuild and write ``universe.csv``; returns the rows."""
    from lab.data import loaders
    as_of, spy = parse_spy(loaders._get_bytes(SPY_URL))
    screener = parse_screener(loaders._get_bytes(SCREENER_URL))

    def volume(symbol: str) -> float:
        try:
            return dollar_volume(loaders.bars(symbol))
        except Exception:
            return 0.0  # no bars, no proof of liquidity: the name stays out until the next refresh

    rows = build(spy, screener, volume, as_of or (today or date.today()).isoformat())
    write(rows)
    return rows


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--refresh', action='store_true', help='download the holdings and rebuild universe.csv')
    args = parser.parse_args(argv)
    rows = refresh() if args.refresh else load()
    by_source = {}
    for row in rows:
        by_source[row['source']] = by_source.get(row['source'], 0) + 1
    print(f'{len(rows)} names as of {rows[0]["as_of"] if rows else "-"}: {by_source}')


if __name__ == '__main__':
    main()

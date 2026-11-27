"""The nightly rater on the owner's PC (#2478): the local model rates the night's names and the desk stores them.

One run (``ops/pc/research_local.sh ratings``, nightly after the idea loop in ``ops/pc/pc_loop.sh``):

1. Names: the weekly rotation (each name of ``lab/ratings/universe.csv`` and ``lab.ratings.crypto`` on one fixed
   weekday, by a hash of its symbol, so the whole book is re-rated every week, about 100 a night) plus event names:
   a close beyond ``EVENT_SIGMA`` standard deviations, a Street call or an earnings report since the last run.
2. Facts: ``lab.ratings.factsheet`` from daily bars (``lab.data.loaders``), the Nasdaq earnings calendar, and Alpaca
   news for the night's names (market-data keys, ``lab.trading.safety.market_data_headers``; without them the sheet
   has no news). Headlines are kept in ``<DESK_RATINGS_DIR>/headlines.jsonl`` so the Street consensus (12 months of
   calls parsed by ``lab.ratings.street``) builds up night by night.
3. The model: Ollama ``LAB_OLLAMA_MODEL`` through ``lab.research.local_ideas._post`` (direct HTTP, then Windows
   ``curl.exe`` from WSL), with ``lab.ratings.rater``'s prompt (the facts first, the Street block last) and
   ``rater.grammar_for`` (the contract's grammar, refs limited to the sheet's ids).
4. ``rater.finish`` validates the answer against the sheet's ids; every answer, kept or refused, goes to
   ``ratings_raw.jsonl``.
5. The kept ratings are pushed to ``POST <DESK_URL>/api/ingest/ratings`` with ``DESK_INGEST_TOKEN`` (``ingest_token``).

``--dry-run`` prints the ratings and pushes nothing; ``--limit N`` rates the first N names; ``--symbols A,B`` rates
those. Nothing here places, sizes or stops an order: the sleeve (ADR 0038) reads the desk database, never this file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lab.ratings import crypto, rater, street, universe  # noqa: E402

EVENT_SIGMA = 2.0
NEWS_DAYS = 30
NEWS_BATCH = 10      # symbols per Alpaca news request
NEWS_PAGES = 3       # pages of 50 stories per batch
EARNINGS_AHEAD = 45  # calendar days of the Nasdaq earnings calendar read for the next report date
PUSH_BATCH = 50
# The edge in front of the desk refuses urllib's default agent with 403 (#3053), so the push names itself.
USER_AGENT = 'desk-ratings-push'
RAW_KEEP_DAYS = 60
NEWS_URL = 'https://data.alpaca.markets/v1beta1/news'

def state_dir() -> Path:
    path = Path(os.environ.get('DESK_RATINGS_DIR') or Path.home() / 'desk-local' / 'ratings')
    path.mkdir(parents=True, exist_ok=True)
    return path


def weekday_of(symbol: str) -> int:
    """The weekday (0 Monday) a name is re-rated on: fixed by its symbol, so a week covers the book once."""
    return int(hashlib.sha256(symbol.encode()).hexdigest(), 16) % 7


def rotation(symbols: list[str], day: date) -> list[str]:
    return [s for s in symbols if weekday_of(s) == day.weekday()]


def is_event(sheet: dict, since: datetime) -> bool:
    """A name to re-rate tonight: a big last move, a Street call since ``since``, or earnings reported since then."""
    facts = {f['id']: f for f in sheet['facts']}
    move = (facts.get('px.move_1d_sigma') or {}).get('value')
    if move is not None and abs(move) >= EVENT_SIGMA:
        return True
    last_report = (facts.get('cal.last_earnings') or {}).get('value')
    if last_report and last_report >= since.date().isoformat():
        return True
    return any(f['id'].startswith('street.') and f['id'] != 'street.consensus' and f['label'][:10] >= since.date().isoformat()
               for f in sheet['facts'])


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def fetch_news(symbols: list[str], now: datetime, get: Callable[[str, dict], dict] | None = None) -> list[dict]:
    """Alpaca news for ``symbols`` over ``NEWS_DAYS`` as the desk's ``{id, at, headline, symbols}`` rows; [] without
    market-data keys."""
    from lab.trading import safety
    headers = safety.market_data_headers()
    if not headers:
        return []

    def _get(url: str, hdrs: dict) -> dict:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=30) as resp:
            return json.loads(resp.read())

    get = get or _get
    start = (now - timedelta(days=NEWS_DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ')
    rows = []
    for i in range(0, len(symbols), NEWS_BATCH):
        token = None
        for _ in range(NEWS_PAGES):
            q = {'symbols': ','.join(symbols[i:i + NEWS_BATCH]),
                 'start': start, 'limit': 50, 'sort': 'desc'}
            if token:
                q['page_token'] = token
            try:
                doc = get(f'{NEWS_URL}?{urllib.parse.urlencode(q)}', headers)
            except Exception as exc:  # noqa: BLE001 - one failed batch keeps the others
                print(f'news batch {i // NEWS_BATCH}: {type(exc).__name__}', file=sys.stderr)
                break
            for n in doc.get('news', []):
                rows.append({'id': str(n['id']), 'at': n['created_at'], 'headline': n['headline'][:200],
                             'symbols': n.get('symbols', [])})
            token = doc.get('next_page_token')
            if not token:
                break
    return rows


def store_headlines(new: list[dict], folder: Path, now: datetime) -> list[dict]:
    """Merge ``new`` into ``headlines.jsonl`` (by id, 13 months kept) and return every kept headline."""
    path = folder / 'headlines.jsonl'
    keep_from = (now - timedelta(days=396)).strftime('%Y-%m-%dT%H:%M:%SZ')
    rows = {r['id']: r for r in _read_jsonl(path) + new if r.get('at', '') >= keep_from}
    tmp = path.with_suffix('.tmp')
    tmp.write_text(''.join(json.dumps(rows[k], sort_keys=True) + '\n' for k in sorted(rows)), encoding='utf-8')
    tmp.replace(path)
    return list(rows.values())


def earnings_dates(symbols: set[str], now: datetime) -> dict[str, dict]:
    """``{symbol: {'last': date or None, 'next': date or None}}`` from the free Nasdaq earnings calendar, from
    yesterday to ``EARNINGS_AHEAD`` days on; {} when the calendar cannot be read."""
    from lab.calendars import earnings
    out: dict[str, dict] = {}
    today = earnings.et_today(now)
    for k in range(-1, EARNINGS_AHEAD + 1):
        day = today + timedelta(days=k)
        if day.weekday() >= 5:
            continue
        try:
            rows = earnings.parse(earnings._fetch_day(day.isoformat()), day.isoformat(), symbols)
        except Exception:  # noqa: BLE001 - a missing day only leaves dates unknown
            continue
        for row in rows:
            if row['symbol'] not in symbols:
                continue
            slot = out.setdefault(row['symbol'], {'last': None, 'next': None})
            if day < today:
                slot['last'] = day.isoformat()
            elif slot['next'] is None:
                slot['next'] = day.isoformat()
    return out


def rate(sheet: dict, chat: Callable[[str, str, dict], str], model: str, calls: list[dict],
         now: datetime) -> tuple[dict | None, dict]:
    """(the validated rating or None, the raw-log row)."""
    raw_row = {'symbol': sheet['symbol'], 'at': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'model': model,
               'prompt_version': rater.PROMPT_VERSION, 'sheet': sheet}
    try:
        text = chat(rater.SYSTEM, rater.prompt(sheet), rater.grammar_for(sheet))
    except Exception as exc:  # noqa: BLE001 - one failed call is logged, the night goes on
        raw_row.update(status='call_failed', error=f'{type(exc).__name__}: {exc}'[:300])
        return None, raw_row
    raw_row['answer'] = text[:6000]
    try:
        rating = rater.finish(text, sheet, model, calls, now)
    except ValueError as exc:  # lab.ratings.schema.Refused is a ValueError, as is text that is not JSON
        raw_row.update(status='refused', reason=str(exc)[:300])
        return None, raw_row
    raw_row['status'] = 'kept'
    return rating, raw_row


def ingest_token(env: dict | None = None, path: Path | None = None) -> str:
    """``DESK_INGEST_TOKEN`` from the environment, else from ``~/.config/desk/ingest_token`` (mode 600, never in git;
    the scheduled loop's non-interactive shell does not read ``~/.bashrc``); '' when neither holds it."""
    env = os.environ if env is None else env
    if env.get('DESK_INGEST_TOKEN'):
        return env['DESK_INGEST_TOKEN'].strip()
    path = path or Path.home() / '.config' / 'desk' / 'ingest_token'
    try:
        return path.read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def push(ratings: list[dict], url: str | None = None, token: str | None = None,
         post: Callable[[str, bytes, dict], dict] | None = None) -> dict:
    """POST the ratings to the desk in batches; ``{stored, refused, batches}``. Raises when the token is missing."""
    url = url or os.environ.get('DESK_URL', 'https://example.com').rstrip('/') + '/api/ingest/ratings'
    token = token if token is not None else ingest_token()
    if not token:
        raise RuntimeError('DESK_INGEST_TOKEN is not set: nothing pushed')

    def _post(target: str, body: bytes, headers: dict) -> dict:
        req = urllib.request.Request(target, body, headers, method='POST')
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())

    post = post or _post
    total = {'stored': 0, 'refused': 0, 'batches': 0}
    for i in range(0, len(ratings), PUSH_BATCH):
        body = json.dumps({'ratings': ratings[i:i + PUSH_BATCH]}).encode()
        doc = post(url, body, {'Content-Type': 'application/json', 'Authorization': f'Bearer {token}',
                               'User-Agent': USER_AGENT})
        total['stored'] += int(doc.get('stored', 0))
        total['refused'] += len(doc.get('refused', []))
        total['batches'] += 1
    return total


def names(rows: list[dict], day: date, only: list[str] | None = None) -> list[dict]:
    """Tonight's rotation, or the ``only`` symbols, as universe rows (coins as ``{symbol, asset}`` rows)."""
    book = {r['symbol']: r for r in rows}
    book.update({c: {'symbol': c, 'asset': 'crypto'} for c in crypto.SYMBOLS})
    if only:
        return [book[s] for s in only if s in book]
    return [book[s] for s in rotation(sorted(book), day)]


def run(*, now: datetime | None = None, limit: int | None = None, only: list[str] | None = None,
        dry_run: bool = False, chat: Callable | None = None, bars: Callable | None = None,
        news: Callable | None = None, dates: Callable | None = None, pusher: Callable | None = None,
        model: str | None = None, folder: Path | None = None) -> dict:
    """One night. Every collaborator can be replaced (the tests run with fakes and no network)."""
    from lab.research import local_ideas
    now = now or datetime.now(timezone.utc)
    folder = folder or state_dir()
    model = model or local_ideas.MODEL
    chat = chat or local_ideas.ollama_chat
    bars = bars or __import__('lab.data.loaders', fromlist=['bars']).bars
    asof = (now - timedelta(hours=12)).date()  # 02:30 local runs on the previous US session's bars
    rows = universe.load()
    state = folder / 'state.json'
    last = json.loads(state.read_text()) if state.exists() else {}
    since = datetime.fromisoformat(last['last_run']) if last.get('last_run') else now - timedelta(days=1)

    tonight = names(rows, now.date(), only)
    stocks = {r['symbol'] for r in rows}
    headlines = store_headlines((news or fetch_news)([r['symbol'] for r in tonight], now), folder, now)
    calls = street.changes(headlines)
    when = (dates or earnings_dates)(stocks, now) if not only or set(only) & stocks else {}
    chosen = {r['symbol'] for r in tonight}
    if not only:  # event names: a re-rate outside the rotation
        for row in rows:
            if row['symbol'] in chosen:
                continue
            try:
                if is_event(rater.sheet_for(row, asof, bars, headlines, calls, when), since):
                    tonight.append(row)
                    chosen.add(row['symbol'])
            except Exception:  # noqa: BLE001 - a name with no bars is skipped
                continue
    if limit is not None:
        tonight = tonight[:limit]

    kept, raw, skipped = [], [], []
    for row in tonight:
        try:
            sheet = rater.sheet_for(row, asof, bars, headlines, calls, when)
        except Exception as exc:  # noqa: BLE001 - no bars: no sheet, no rating
            skipped.append(f'{row["symbol"]}: {type(exc).__name__}')
            continue
        rating, log_row = rate(sheet, chat, model, calls, now)
        raw.append(log_row)
        if rating:
            kept.append(rating)
            if dry_run:
                print(json.dumps(rating, sort_keys=True))
    raw_path = folder / 'ratings_raw.jsonl'
    keep_from = (now - timedelta(days=RAW_KEEP_DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ')
    old = [r for r in _read_jsonl(raw_path) if r.get('at', '') >= keep_from]
    raw_path.write_text(''.join(json.dumps(r, sort_keys=True) + '\n' for r in old + raw), encoding='utf-8')
    pushed = {'stored': 0, 'refused': 0, 'batches': 0}
    if kept and not dry_run:
        pushed = (pusher or push)(kept)
        state.write_text(json.dumps({'last_run': now.isoformat()}))
    summary = {'names': len(tonight), 'kept': len(kept), 'refused': sum(r.get('status') == 'refused' for r in raw),
               'failed': sum(r.get('status') == 'call_failed' for r in raw), 'skipped': skipped, 'pushed': pushed,
               'model': model, 'prompt_version': rater.PROMPT_VERSION, 'dry_run': dry_run}
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--dry-run', action='store_true', help='print the ratings, push nothing')
    parser.add_argument('--limit', type=int, default=None, help='rate at most this many names')
    parser.add_argument('--symbols', default='', help='comma-separated names to rate instead of the rotation')
    args = parser.parse_args(argv)
    only = [s.strip().upper() for s in args.symbols.split(',') if s.strip()] or None
    summary = run(limit=args.limit, only=only, dry_run=args.dry_run)
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary['kept'] or not summary['names'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

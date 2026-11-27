"""The macro board: every official macro read the desk has, in one place, with what is unusual today first, so a
routine or the terminal reads one page instead of eleven endpoints:

* ``flags``: ``lab.macro.flags`` over the reads below (empty on an ordinary day);
* ``health``: how many sources answered, and each one that failed, is missing or has not printed in over a year
  (a wrong or discontinued series id reads here instead of silently dropping a line);
* ``sections``: prints, real-time growth, rates, liquidity, expectations, labor, the consumer, financial conditions,
  industry, money and bank credit, and the dollar and commodities, each with its read in words, ``as_of`` (when its
  read was taken: each is cached on its own, so it can be older than the board's ``at``) and its sources (name, series,
  ``source`` (the agency, and how it was fetched), tier, FRED page, status, date of the latest print), in that order;
* ``drivers``: the economy data that sets a live sleeve's target today (``lab.macro.drivers``: the credit spread
  against the level that flips the credit filter), first because it is the only part an order depends on;
* ``new_prints``: the series whose latest print first appeared in the last ``NEW_HOURS`` hours (``seen_prints``: the
  print date each series showed is kept under ``LAB_LIVE_DIR``, and a later date is a new print, timed when first seen),
  newest first, so a reader sees what is new today without re-reading every source.

The reads load in parallel (each is cached on its own for 3 hours). ``read()`` serves the board, ``/api/macro`` serves
it and ``python -m lab.macro.board`` prints it as text. Descriptive only: no order input (``drivers`` restates a live
sleeve's own rule; the trader never reads it).
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.core import fsio
from lab.macro import conditions, consumer, credit, dollar, growth, expectations, industry, labor, liquidity, flags as macro_flags, prints, rates
from lab.paths import DATA_LIVE
from lab.desk.sentiment import loads as enabled  # live state is written only in the served process (tests never touch it)

SECTIONS = (  # key, title, module
    ('prints', 'Latest official prints', prints),
    ('growth', 'Real-time growth', growth),
    ('rates', 'Rates and credit', rates),
    ('liquidity', 'Dollar liquidity', liquidity),
    ('expectations', 'Inflation expectations', expectations),
    ('labor', 'Labor market', labor),
    ('consumer', 'Housing and the household', consumer),
    ('conditions', 'Financial conditions', conditions),
    ('industry', 'Factories and business investment', industry),
    ('credit', 'Money and bank credit', credit),
    ('dollar', 'The dollar and commodities', dollar),
)


STALE_DAYS = 400  # no print for this long: the series was likely discontinued or renamed
NEW_HOURS = 24      # a print first seen this recently is new
RELEASE_GAP_DAYS = 7  # a daily market series (yields, spreads, the dollar) moves every day: only a print this far
                      # from the one before (weekly claims and slower) is a release
SEEN_FILE = 'macro_prints_seen.json'


def _seen_path(live_dir=None) -> Path:
    return Path(live_dir or os.environ.get('LAB_LIVE_DIR', DATA_LIVE)) / SEEN_FILE


def seen_prints(reads: dict, now: datetime, live_dir=None) -> list[dict]:
    """The series in ``reads`` (section key -> its read) whose latest print first appeared in the last ``NEW_HOURS``:
    {section, name, series, date, previous, value, seen_at, source, url}, newest first. The store keeps, per series, the
    print date it last showed and when that date first appeared; a later date is a new print. A series seen for the
    first time (the store's first run, or a series added since) is a baseline, never new, and a daily market series
    (a print fewer than ``RELEASE_GAP_DAYS`` after the one before) is not a release. Best effort: a failed write keeps
    the old store."""
    path = _seen_path(live_dir)
    try:
        store = json.loads(path.read_text())
        store = store if isinstance(store, dict) else {}
    except (OSError, ValueError):
        store = {}
    stamp, out, cut = now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), {}, now - timedelta(hours=NEW_HOURS)
    for key, title, _ in SECTIONS:
        for s in ((reads.get(key) or {}).get('series') or {}).values():
            sid, when = s.get('series'), s.get('date') or s.get('week_ending')
            if s.get('status') != 'ok' or not sid or not when or sid in out:
                continue
            prev = store.get(sid) if isinstance(store.get(sid), dict) else None
            if prev is None:
                store[sid] = {'date': when, 'seen': None, 'previous': None}  # a baseline, not a print
            elif when > (prev.get('date') or ''):
                store[sid] = {'date': when, 'seen': stamp, 'previous': prev.get('date')}
            entry = store[sid]
            seen = entry.get('seen')
            prior = entry.get('previous')
            release = not prior or (date.fromisoformat(when[:10]) - date.fromisoformat(prior[:10])).days >= RELEASE_GAP_DAYS
            if seen and release and entry.get('date') == when and datetime.fromisoformat(seen.replace('Z', '+00:00')) >= cut:
                out[sid] = {'section': title, 'name': s.get('name'), 'series': sid, 'date': when,
                            'previous': entry.get('previous'), 'value': s.get('value'), 'seen_at': seen,
                            'source': s.get('source'), 'url': s.get('url')}
    try:
        fsio.write_json_atomic(path, store, fsync=False, sort_keys=True)
    except OSError:
        pass
    return sorted(out.values(), key=lambda r: (r['seen_at'], r['date']), reverse=True)


def new_text(rows: list[dict]) -> list[str]:
    """The new prints in words, for the brief and the text board: 'Producer prices (PPIFIS): 2026-09-01 print, first
    seen 12:31 UTC (Federal Reserve via FRED)'."""
    return [f"{r['name']} ({r['series']}): {r['date']} print, first seen {r['seen_at'][11:16]} UTC ({r['source']})"
            for r in rows]


def _sources(r: dict) -> list[dict]:
    out = []
    for s in (r.get('series') or {}).values():
        row = {k: s[k] for k in ('name', 'series', 'source', 'tier', 'url', 'status') if s.get(k) is not None}
        if s.get('date') or s.get('week_ending'):
            row['date'] = s.get('date') or s['week_ending']
        out.append(row)
    return out


def health(sections: list[dict], today: date | None = None) -> dict:
    """How many sources answered, and every one that failed, is missing or is stale, by name and section."""
    today, rows, bad = today or datetime.now(timezone.utc).date(), 0, []
    for s in sections:
        if s.get('error'):
            bad.append({'section': s['title'], 'problem': f"section failed ({s['error']})"})
        for src in s['sources']:
            rows += 1
            age = (today - date.fromisoformat(src['date'][:10])).days if src.get('date') else None
            problem = (f"{src['status']}" if src.get('status') != 'ok' else
                       f'no print for {age} days' if age is not None and age > STALE_DAYS else None)
            if problem:
                bad.append({'section': s['title'], 'name': src.get('name'), 'series': src.get('series'),
                            'problem': problem})
    return {'sources': rows, 'ok': rows - sum('name' in b for b in bad), 'problems': bad}


def _drivers(now: datetime) -> list[dict] | None:
    """The live drivers, or None when they cannot be read (the board then serves no ``drivers`` key: unknown, which is
    not the same as none)."""
    try:
        from lab.macro import drivers as macro_drivers
        return macro_drivers.drivers(now)
    except Exception:  # the board serves without them; the trader never reads this
        return None


def read(reads: dict | None = None, now: datetime | None = None, live_dir=None, drivers: list | None = None) -> dict:
    """GET /api/macro: the live drivers, ranked flags, then each section's read in words with its sources. ``reads``
    injects the reads by section key (tests); otherwise each module's ``read()`` runs, in parallel. ``new_prints`` is
    tracked and ``drivers`` read (``lab.macro.drivers``) in the served process, or when ``live_dir`` / ``drivers`` is
    given (tests)."""
    now = now or datetime.now(timezone.utc)
    track = live_dir is not None or enabled()
    if drivers is None and enabled():
        drivers = _drivers(now)
    if reads is None:
        def one(mod):
            try:
                return mod.read()
            except Exception as e:  # a section that fails is reported, never raised
                return {'error': type(e).__name__}
        with ThreadPoolExecutor(len(SECTIONS)) as pool:
            reads = dict(zip((k for k, _, _ in SECTIONS), pool.map(one, (m for _, _, m in SECTIONS))))
    sections = []
    for key, title, mod in SECTIONS:
        r = reads.get(key) or {}
        sections.append({'key': key, 'title': title, 'lines': mod.brief_text(r) if 'error' not in r else [],
                         'as_of': r.get('at'), 'sources': _sources(r), **({'error': r['error']} if 'error' in r else {})})
    fl = macro_flags.flags(reads.get('rates'), reads.get('liquidity'), reads.get('expectations'), reads.get('labor'),
                           reads.get('consumer'), reads.get('conditions'), reads.get('industry'),
                           reads.get('prints'), reads.get('dollar'), reads.get('credit'),
                           reads.get('growth'))
    return {'at': now.isoformat(timespec='seconds'), **({'drivers': drivers} if drivers is not None else {}),
            'flags': macro_flags.brief_text(fl),
            'new_prints': seen_prints(reads, now, live_dir) if track else [],
            'health': health(sections), 'sections': sections,
            'note': 'Official tier-1 sources (BLS, BEA, Census, the Fed and Treasury via FRED); each section dated in its '
                    'lines. Flags rank what is unusual today; none means an ordinary macro day.'}


def text(board: dict) -> str:
    """The board as plain text, for a routine to read."""
    out = [f"Macro board at {board['at']}", '', 'Sets a live trade:']
    drivers = board.get('drivers')
    out += (['- unavailable'] if drivers is None else
            [f"- {r['text']}" for r in drivers] or ['- nothing: no live sleeve trades on an economic series'])
    out += ['', 'Unusual today:']
    out += [f'- {f}' for f in board['flags']] or ['- nothing: an ordinary macro day']
    out += ['', f'New prints in the last {NEW_HOURS} hours:']
    out += [f'- {line}' for line in new_text(board.get('new_prints') or [])] or ['- none']
    for s in board['sections']:
        read_at = f" (read {s['as_of'][:16].replace('T', ' ')} UTC)" if s.get('as_of') else ''
        out += ['', s['title'] + (f" (failed: {s['error']})" if s.get('error') else read_at)]
        out += [f'- {line}' for line in s['lines']] or ['- no reading']
    h = board.get('health') or {}
    if h:
        out += ['', f"Sources: {h['ok']} of {h['sources']} ok"]
        out += [f"- {b['section']}: {b.get('name') or 'section'} ({b.get('series') or '-'}): {b['problem']}"
                for b in h['problems']]
    return '\n'.join(out)


if __name__ == '__main__':
    board = read()
    print(json.dumps(board, indent=1) if '--json' in sys.argv else text(board))

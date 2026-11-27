"""Recall: the past cases like today's, with how each turned out, for the AI jobs' existing prompts (#2763).

A deterministic read of the desk database (``lab.core.desk_db``, ADR 0028): no model call, no network, no new table.
It is evidence for the prompt only: nothing that sizes, stops, caps, kills or gates reads it.

* ``cases(con, 'desk_ideas', ...)``: the scored shadow ideas (streams ``shadow_ideas`` and ``shadow_idea_scores``,
  ``lab.analyst.shadow_ideas``). The outcome is the idea's first score: the return after costs and against SPY. An
  idea not yet scored has no outcome and is not a case.
* ``cases(con, 'forecaster', ...)``: the settled forecasts in the newest ``forecast_posts`` copy, with the outcome
  and the AI's and the market's Brier scores.
* ``lessons(con)``: ``desk_brief``'s own lessons (stream ``analyst/history``, kind ``brief``, ``receipt.lesson``) with
  what followed: the next brief's ``our_book`` line and the shadow-idea scores recorded before that next brief.

Similarity, in this order and with no model: the same symbol (upper case; for a forecast, its Kalshi series, the
ticker before its first ``-``), then the same trigger (a forecast's category), then the same regime label. A row that
names no trigger or regime (every row written before #2763) matches on what it has. Cases are newest first within
each tier, at most ``N`` of them. Each line is at most ``CASE_CHARS`` and the block at most ``BLOCK_CHARS``
characters.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

N = 5
CASE_CHARS = 240
BLOCK_CHARS = 1500
JOBS = ('desk_ideas', 'forecaster')


def read(db: Path | None, fn: Callable[[sqlite3.Connection], list]) -> tuple[list, str | None]:
    """``(fn(con), None)`` over the desk database at ``db`` (``lab.core.desk_db``; None: its default), closed after; on any
    error ``([], reason)``. Recall never costs a run: the job runs without it and logs the reason on its row."""
    from lab.core import desk_db
    try:
        con = desk_db.connect(db)
    except Exception as e:  # noqa: BLE001 - a job runs without recall rather than failing
        return [], f'{type(e).__name__}: {e}'[:200]
    try:
        return fn(con), None
    except Exception as e:  # noqa: BLE001 - a malformed record or input, the same
        return [], f'{type(e).__name__}: {e}'[:200]
    finally:
        con.close()


def note(found: list, error: str | None) -> str:
    """The run row's recall note: ``recalled: n``, with the reason when recall failed."""
    return f'recalled: {len(found)}' + (f' (recall failed: {error})' if error else '')


def regime_of(market_read) -> str | None:
    """The regime label in a market read (``/api/market_read`` ``regime``: ``{label, ...}``, or a bare label)."""
    reg = (market_read or {}).get('regime') if isinstance(market_read, dict) else None
    label = reg.get('label') if isinstance(reg, dict) else reg
    return str(label) if isinstance(label, str) and label and label != 'unknown' else None


def _rows(con: sqlite3.Connection, stream: str) -> list[dict]:
    """The stream's records as dicts, oldest first; a body that is not a JSON object is left out."""
    out = []
    for at, body in con.execute('SELECT at, body FROM records WHERE stream = ? ORDER BY id', (stream,)):
        try:
            row = json.loads(body)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append({**row, '_at': at})
    return out


def _cut(text, limit: int = CASE_CHARS) -> str:
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _pct(v) -> str:
    return 'n/a' if _num(v) is None else f'{v:+.2f}%'


def _idea_cases(con: sqlite3.Connection) -> list[dict]:
    first: dict[str, dict] = {}
    for s in _rows(con, 'shadow_idea_scores'):
        first.setdefault(str(s.get('idea_id')), s)  # the first score only, as the warehouse's ai.shadow_ideas
    out = []
    for i in _rows(con, 'shadow_ideas'):
        s = first.get(str(i.get('id')))
        if s is None:
            continue
        sym = str(i.get('symbol') or '').upper()
        why = (s.get('exit') or {}).get('reason') if isinstance(s.get('exit'), dict) else None
        text = (f"{str(i.get('decided_at') or '')[:10]} {sym} {i.get('side')} ({i.get('verdict') or 'no verdict'}): "
                f"{_pct(s.get('return_pct'))} after costs, {_pct(s.get('excess_pct'))} vs SPY, exit {why or 'n/a'}. "
                f"Thesis: {i.get('thesis') or ''}")
        out.append({'kind': 'idea', 'id': i.get('id'), 'at': str(i.get('decided_at') or i['_at'] or ''), 'symbol': sym,
                    'triggers': [str(t) for t in i['triggers']] if isinstance(i.get('triggers'), list) else [],
                    'regime': i.get('regime'),
                    'outcome': {'return_pct': s.get('return_pct'), 'excess_pct': s.get('excess_pct'), 'exit': why},
                    'text': _cut(text)})
    return out


def _series(market) -> str:
    return str(market or '').upper().split('-')[0]


def _forecast_cases(con: sqlite3.Connection) -> list[dict]:
    try:
        row = con.execute('SELECT forecasts FROM forecast_posts ORDER BY id DESC LIMIT 1').fetchone()
    except sqlite3.Error:  # a desk database from before forecast_posts
        return []
    try:
        forecasts = json.loads(row[0]) if row else []
    except ValueError:
        return []
    out = []
    for f in forecasts if isinstance(forecasts, list) else []:
        if not isinstance(f, dict) or f.get('outcome') is None:
            continue
        text = (f"{str(f.get('settled_at') or '')[:10]} {f.get('market')}: forecast {f.get('probability')}, settled "
                f"{'yes' if f.get('outcome') else 'no'}, Brier AI {f.get('brier_ai', 'n/a')} vs market "
                f"{f.get('brier_market', 'n/a')}. {f.get('question') or ''}")
        out.append({'kind': 'forecast', 'id': f.get('id'), 'at': str(f.get('settled_at') or ''),
                    'symbol': _series(f.get('market')), 'triggers': [str(f['category'])] if f.get('category') else [],
                    'regime': f.get('regime'), 'outcome': {k: f.get(k) for k in ('outcome', 'brier_ai', 'brier_market')},
                    'text': _cut(text)})
    return out


def _tier(case: dict, symbols: set, triggers: set, regime) -> int | None:
    if case['symbol'] and case['symbol'] in symbols:
        return 0
    if triggers & set(case['triggers']):
        return 1
    if regime and case.get('regime') == regime:
        return 2
    return None


def cases(con: sqlite3.Connection | None, job: str, symbols=(), triggers=(), regime: str | None = None,
          n: int = N) -> list[dict[str, Any]]:
    """At most ``n`` past cases like today's for ``job`` (one of ``JOBS``), best tier first and newest first within a
    tier: ``{kind, id, at, symbol, triggers, regime, outcome, text, tier}``. A pure read; an unreadable database
    gives []."""
    if con is None or job not in JOBS:
        return []
    key = _series if job == 'forecaster' else (lambda s: str(s).upper())
    want = {key(s) for s in symbols or [] if s}
    fired = {str(t) for t in triggers or [] if t}
    try:
        pool = _idea_cases(con) if job == 'desk_ideas' else _forecast_cases(con)
    except sqlite3.Error:
        return []
    picked = [{**c, 'tier': t} for c in pool if (t := _tier(c, want, fired, regime)) is not None]
    picked.sort(key=lambda c: c['at'], reverse=True)
    picked.sort(key=lambda c: c['tier'])  # stable: newest first within each tier
    return picked[:max(n, 0)]


def _followed(brief_at: str, nxt: dict, scores: list[dict]) -> dict:
    until = str(nxt.get('at') or nxt['_at'] or '')
    rets = [r for s in scores if brief_at < str(s.get('scored_at') or '') <= until
            for r in [_num(s.get('return_pct'))] if r is not None]
    return {'our_book': nxt.get('our_book'), 'scores': len(rets),
            'mean_return_pct': round(sum(rets) / len(rets), 3) if rets else None}


def lessons(con: sqlite3.Connection | None, n: int = N) -> list[dict[str, Any]]:
    """``desk_brief``'s last ``n`` lessons, newest first: ``{at, lesson, regime, followed, text}``. ``followed`` is the
    next brief's ``our_book`` with the count and mean return of the shadow-idea scores recorded between the two
    briefs, or None for the newest brief (nothing has followed yet). A pure read; an unreadable database gives []."""
    if con is None:
        return []
    try:
        briefs = [b for b in _rows(con, 'analyst/history') if b.get('kind') == 'brief']
        scores = _rows(con, 'shadow_idea_scores')
    except sqlite3.Error:
        return []
    briefs.sort(key=lambda b: str(b.get('at') or b['_at'] or ''))
    out = []
    for k, b in enumerate(briefs):
        lesson = (b.get('receipt') or {}).get('lesson') if isinstance(b.get('receipt'), dict) else None
        if not lesson:
            continue
        at = str(b.get('at') or b['_at'] or '')
        followed = _followed(at, briefs[k + 1], scores) if k + 1 < len(briefs) else None
        then = ('nothing yet (the newest brief)' if followed is None else
                f"next brief's book: {followed['our_book'] or 'n/a'}; {followed['scores']} idea score(s)"
                + ('' if followed['mean_return_pct'] is None else f", mean {_pct(followed['mean_return_pct'])}"))
        out.append({'at': at, 'lesson': lesson, 'regime': b.get('regime'), 'followed': followed,
                    'text': _cut(f'{at[:10]} lesson: {lesson} Then: {then}')})
    return out[::-1][:max(n, 0)]


def block(items: list[dict], title: str = 'Recalled past cases') -> str:
    """The prompt block for ``cases`` or ``lessons``: '' when there is none, else a header and one line per item (at
    most ``N``), the whole at most ``BLOCK_CHARS`` characters, whole lines only."""
    head = f'\n{title} (evidence of how similar calls went, never a rule; newest first):\n'
    out = head
    for it in (items or [])[:N]:
        line = f"- {_cut(it.get('text') or '')}\n"
        if len(out) + len(line) > BLOCK_CHARS:
            break
        out += line
    return '' if out == head else out

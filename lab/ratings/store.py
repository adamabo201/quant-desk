"""Ratings in the desk database (#2478): what ``POST /api/ingest/ratings`` stores and ``GET /api/ratings`` serves.

``ingest`` validates each pushed rating with ``lab.ratings.schema.validate`` (the check the PC ran before sending) and
appends the good ones to the ``ratings`` table (migration 0008); a rating already stored (same symbol, time and model)
is kept once. ``view`` is the newest rating per name with its Street summary. The table is append-only history: the
record (``lab.ratings.scorecard``) scores every row, not only the newest.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from lab.ratings import schema

MAX_BATCH = 200
STALE_DAYS = 8
LABEL = 'Model view, not advice; paper only.'


def ingest(con: sqlite3.Connection, body: dict, now: datetime | None = None) -> tuple[int, dict]:
    """(HTTP status, answer) for one pushed batch ``{"ratings": [...]}``: 200 when at least one rating is stored or
    already held, 422 when the body is malformed or every rating is refused. Refusals are listed by index."""
    now = now or datetime.now(timezone.utc)
    ratings = body.get('ratings') if isinstance(body, dict) else None
    if not isinstance(ratings, list) or not 0 < len(ratings) <= MAX_BATCH:
        return 422, {'error': 'bad_batch', 'detail': f'"ratings" must be a list of 1..{MAX_BATCH}'}
    stored, held, refused = 0, 0, []
    received = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    with con:
        for i, raw in enumerate(ratings):
            try:
                doc = schema.validate(raw)
            except schema.Refused as exc:
                refused.append({'index': i, 'symbol': str((raw or {}).get('symbol', ''))[:12] if isinstance(raw, dict)
                                else '', 'reason': str(exc)[:200]})
                continue
            cur = con.execute(
                'INSERT OR IGNORE INTO ratings (symbol, asset, asof, at, model, prompt_version, sheet_sha, rating, '
                'conviction, target_pct, doc, received_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (doc['symbol'], doc['asset'], doc['asof'], doc['at'], doc['model'], doc['prompt_version'],
                 doc['sheet_sha'], doc['rating'], doc['conviction'], doc['target_pct'],
                 json.dumps(doc, sort_keys=True), received))
            if cur.rowcount:
                stored += 1
            else:
                held += 1
    answer = {'stored': stored, 'already_held': held, 'refused': refused}
    return (200 if stored or held else 422), answer


def newest(con: sqlite3.Connection) -> list[dict]:
    """The newest stored rating of each name (its whole validated document), by symbol."""
    rows = con.execute('SELECT r.doc FROM ratings r JOIN (SELECT symbol, MAX(at) AS at FROM ratings GROUP BY symbol) m '
                       'ON r.symbol = m.symbol AND r.at = m.at ORDER BY r.symbol, r.id DESC').fetchall()
    out, seen = [], set()
    for (doc,) in rows:
        rating = json.loads(doc)
        if rating['symbol'] not in seen:  # two models at the same second: the later row
            seen.add(rating['symbol'])
            out.append(rating)
    return out


def view(con: sqlite3.Connection, now: datetime | None = None) -> dict:
    """``GET /api/ratings``: every name's newest rating, each marked ``stale`` past ``STALE_DAYS``, the counts by
    rating, and the agreement with the Street over the names the banks cover (above 90% the desk is copying them)."""
    now = now or datetime.now(timezone.utc)
    ratings = newest(con)
    for rating in ratings:
        age = now - datetime.fromisoformat(rating['at'].replace('Z', '+00:00'))
        rating['age_days'] = round(age.total_seconds() / 86400, 1)
        rating['stale'] = rating['age_days'] > STALE_DAYS
    covered = [r for r in ratings if r['street_stance'] != 'no-coverage']
    agree = sum(r['street_stance'] == 'agree' for r in covered)
    return {
        'label': LABEL,
        'as_of': max((r['at'] for r in ratings), default=None),
        'count': len(ratings),
        'stale': sum(r['stale'] for r in ratings),
        'by_rating': {k: sum(r['rating'] == k for r in ratings) for k in schema.RATINGS},
        'street': {'covered': len(covered), 'agree': agree,
                   'agreement': round(agree / len(covered), 3) if covered else None,
                   'copying': bool(covered) and agree / len(covered) > 0.9,
                   'coverage': 'headlines'},
        'ratings': ratings,
    }

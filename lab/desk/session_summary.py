"""``session_summary``: the Desk lead's projection of ``/api/market_read`` (#230, Astra's contract in comment 5855853352).

Two blocks that never borrow from each other:

* ``facts``: the deterministic market read (``lab.desk.regime.summarize``), its compute time and the source/as_of/status of
  each input it read. Never labelled AI (``source: 'data'``).
* ``analyst``: the desk analyst's retained brief (``lab.analyst.documents.load('brief')``, fresh or not) with its own acceptance
  time, its points still linked to their numbered sources, and its review receipt (evidence window and ids). Its
  ``freshness`` is the brief's alone under the six-hour policy (``BRIEF_MAX_AGE_HOURS``, the one ``lab.desk.regime.build``
  applies), never combined with the ideas' or reviews' times, and session-aware (critic round 1, rank 20): a brief
  accepted during a session's regular hours is that session's (``applies_to_session``) and reads ``pre_close`` once the
  session has closed, never ``fresh`` beside the closed session's facts. Null when no brief was ever accepted.

* ``rates`` (#122 item 3): the strip's Treasury reference, the 10-year par yield with its quote date, comparison date,
  daily period and status always served beside the change.

Nothing here invents a time: a missing or unreadable timestamp is null (freshness ``unknown``), never the request
time, and there is no generated-at or next-run field. Pure: no network, no model, no write; the caller passes ``now``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from lab.desk import regime

BRIEF_MAX_AGE_HOURS = 6  # the brief's prose replaces the data summary for this long (terminal/service.build_market_read)
FUTURE_SLACK = timedelta(minutes=5)  # an acceptance time further ahead than this is not trusted (freshness unknown)
INPUTS_MAX, POINTS_MAX, REFS_MAX, SOURCES_MAX, EVIDENCE_IDS_MAX = 12, 5, 10, 30, 30
STATUS_RANK = {'ok': 0, 'partial': 1, 'stale': 2, 'missing': 3}
# analyst.freshness; 'missing' = no brief (analyst is null); 'pre_close' (additive, critic round 1): written during a
# session that has since closed, within the six hours
FRESHNESS = ('fresh', 'pre_close', 'stale', 'missing', 'unknown')


def clip(x, limit: int) -> str | None:
    """A served string: text cut to ``limit`` characters; None for anything that is not a non-empty string."""
    return x.strip()[:limit] or None if isinstance(x, str) else None


def when(stamp) -> datetime | None:
    """An ISO time as aware UTC, else None (never a substitute time)."""
    return regime._when(stamp) if isinstance(stamp, str) and stamp.strip() else None


def _worst(statuses) -> str:
    return max(statuses, key=lambda s: STATUS_RANK.get(s, 3), default='missing')


def _input(src: dict) -> dict:
    """One market-read source (``read.sources``) as ``{source, as_of, status, error, freshness}``: ``error`` when its
    read failed, ``missing`` when it returned nothing, else ``ok``. ``as_of`` is the source's own time or session date,
    as served. ``freshness`` (additive, #122) is whether that observation is current (``ok``, ``stale``, ``partial``,
    ``missing``) where the read judges it, else null: a source can answer (``status: 'ok'``) with stale data."""
    error = clip(src.get('error'), 200)
    status = 'error' if error else 'ok' if src.get('ok') else 'missing'
    as_of = src.get('as_of')
    fresh = src.get('freshness')
    return {'source': clip(src.get('name'), 120), 'as_of': clip(as_of, 40) if isinstance(as_of, str) else None,
            'status': status, 'error': error, 'freshness': fresh if fresh in STATUS_RANK else None}


def facts(read: dict | None, now: datetime, stale_after_s: float, job_error: str | None = None) -> dict:
    """The deterministic block. ``status``: ``missing`` without a read; else the worst of the regime score's own status
    (``regime.metric.status``: ok/partial/stale/missing), ``partial`` when any input failed or returned nothing, and
    ``stale`` when the read was computed more than ``stale_after_s`` ago (its refresh is not landing). ``error`` is the
    last refresh error, served next to the last good read."""
    error = clip(job_error, 300)
    if not isinstance(read, dict):
        return {'source': 'data', 'headline': None, 'summary': None, 'computed_at': None, 'status': 'missing', 'inputs': [],
                'error': error}
    today = read.get('today') if isinstance(read.get('today'), dict) else {}
    analyst_prose = today.get('source') == 'analyst'  # the deterministic text then sits in data_headline / data_summary
    headline = today.get('data_headline') if analyst_prose else today.get('headline')
    summary = today.get('data_summary') if analyst_prose else today.get('summary')
    inputs = [_input(s) for s in (read.get('sources') or []) if isinstance(s, dict)][:INPUTS_MAX]
    computed = when(read.get('at'))
    score = ((read.get('regime') or {}).get('metric') or {}).get('status') if isinstance(read.get('regime'), dict) else None
    statuses = [score or 'missing']
    if any(i['status'] != 'ok' for i in inputs):
        statuses.append('partial')
    if computed is None or (now - computed).total_seconds() > stale_after_s:
        statuses.append('stale')
    return {'source': 'data', 'headline': clip(headline, 300), 'summary': clip(summary, 1200),
            'computed_at': regime._iso(computed) if computed else None, 'status': _worst(statuses), 'inputs': inputs,
            'error': error}


def session_state(t: datetime) -> tuple[str, str | None]:
    """(New York date, NYSE state) at ``t``: ``pre`` (04:00-09:30), ``open`` (09:30 to the close ``lab.calendars.nyse
    .close_time`` gives: 13:00 on a listed early close), ``after`` (the close to 20:00), ``closed`` (otherwise and at
    weekends) or ``holiday`` (a listed full-day closure); the state is None beyond the calendar's covered years."""
    from lab.calendars import nyse as nyse_calendar
    local = t.astimezone(regime.NY)
    day, minutes = local.date(), local.hour * 60 + local.minute
    if not nyse_calendar.covers(day):
        return day.isoformat(), None
    if day.weekday() >= 5:
        return day.isoformat(), 'closed'
    if day.isoformat() in nyse_calendar.HOLIDAYS:
        return day.isoformat(), 'holiday'
    h, m = nyse_calendar.close_time(day)
    close = h * 60 + m
    return day.isoformat(), ('pre' if 240 <= minutes < 570 else 'open' if 570 <= minutes < close else 'after' if close <= minutes < 1200
                             else 'closed')


def brief_session(accepted: datetime | None) -> str | None:
    """The NYSE session a brief was written in: its acceptance's New York date when that falls in the session's regular
    hours (``session_state`` 'open'), else None (a pre-market, after-hours, weekend or holiday brief names no session: it
    is not inferred)."""
    if accepted is None:
        return None
    day, state = session_state(accepted)
    return day if state == 'open' else None


def freshness(accepted: datetime | None, now: datetime, max_age_hours: float = BRIEF_MAX_AGE_HOURS) -> str:
    """The brief's freshness, an enum (``FRESHNESS``): ``fresh`` within ``max_age_hours`` of its acceptance (inclusive,
    as ``lab.analyst.documents.load`` keeps it), ``stale`` after, ``unknown`` when its acceptance time is missing, unreadable or
    in the future. Within the six hours, a brief written during a session's regular hours (``brief_session``) reads
    ``pre_close`` once that session has closed: at ``now`` the NYSE state is no longer that day's 'open' (it is 'after' or
    'closed' that evening; critic round 1, rank 20: a 14:43 ET brief was served 'fresh' at 16:28 ET beside the closed
    session's facts). ``missing`` means there is no brief: the ``analyst`` block is then null, so this never returns it."""
    if accepted is None or accepted - now > FUTURE_SLACK:
        return 'unknown'
    if now - accepted > timedelta(hours=max_age_hours):
        return 'stale'
    written = brief_session(accepted)
    return 'pre_close' if written and session_state(now) != (written, 'open') else 'fresh'


def analyst_brief(doc: dict | None, now: datetime) -> dict | None:
    """The retained brief as served, or None when there is none (or it is not an analyst brief): ``sources``
    ``[{n, headline, url, at, source}]`` (``n`` the 1-based citation number, ``url`` https or null, ``at`` the story's
    publish time as ISO UTC or null when unreadable, ``source`` its outlet or null; #2218) and ``points``
    ``[{title, detail, refs}]`` (``refs`` the source ``n`` values the point cites, as the analyst recorded them: a ref
    with no matching source stays visible rather than being dropped). ``freshness`` is one of ``FRESHNESS``.
    ``evidence_ids`` and ``evidence_window`` are null when the brief carries no receipt (unknown), and ``evidence_ids``
    is [] when its receipt cited none. ``applies_to_session`` is the NYSE session the brief was written in when it was
    accepted during that session's regular hours (``brief_session``; critic round 1), else null: a brief accepted
    outside regular hours, or one whose acceptance time is not trusted (freshness ``unknown``), names none."""
    if not isinstance(doc, dict) or doc.get('source') != 'analyst' or not clip(doc.get('headline'), 300):
        return None
    sources = []
    for s in (doc.get('sources') or [])[:SOURCES_MAX]:
        n = s.get('n') if isinstance(s, dict) else None
        if isinstance(n, int) and not isinstance(n, bool):
            url = s.get('url')
            sources.append({'n': n, 'headline': clip(s.get('headline'), 300),
                            'url': url[:500] if isinstance(url, str) and url.startswith('https://') else None,
                            'at': regime._iso(published) if (published := when(s.get('at'))) else None,
                            'source': clip(s.get('source'), 80)})
    points = []
    for p in (doc.get('points') or [])[:POINTS_MAX]:
        if not isinstance(p, dict):
            continue
        points.append({'title': clip(p.get('title'), 300), 'detail': clip(p.get('detail'), 1200),
                       'refs': [r for r in (p.get('refs') or []) if isinstance(r, int) and not isinstance(r, bool)][:REFS_MAX]})
    receipt = doc.get('receipt') if isinstance(doc.get('receipt'), dict) else None
    window = receipt.get('window') if receipt and isinstance(receipt.get('window'), dict) else None
    ids = receipt.get('evidence_ids') if receipt else None
    accepted = when(doc.get('at'))
    fresh = freshness(accepted, now)
    return {'source': 'analyst', 'model': clip(doc.get('model'), 80), 'headline': clip(doc.get('headline'), 300),
            'summary': clip(doc.get('summary'), 1200), 'points': points, 'sources': sources,
            'accepted_at': regime._iso(accepted) if accepted else None,
            'evidence_window': {'from': clip(window.get('from'), 10), 'to': clip(window.get('to'), 10)} if window else None,
            'evidence_ids': [x[:128] for x in ids if isinstance(x, str)][:EVIDENCE_IDS_MAX] if isinstance(ids, list) else None,
            'freshness': fresh, 'max_age_hours': BRIEF_MAX_AGE_HOURS,
            'applies_to_session': brief_session(accepted) if fresh != 'unknown' else None}


def observed_session(read: dict | None) -> dict:
    """``{market: 'NYSE', date, state, as_of}``: the NYSE session the facts were observed in, judged at their compute
    time (``as_of``, ISO UTC), never the request time. ``date`` is that time's New York date (YYYY-MM-DD); ``state`` is
    ``pre`` (04:00-09:30), ``open`` (09:30 to the close ``lab.calendars.nyse.close_time`` gives: 13:00 on a listed early
    close), ``after`` (the close to 20:00), ``closed`` (otherwise and at weekends) or ``holiday`` (a listed full-day
    closure). ``state`` is null beyond the calendar's covered years (``nyse_calendar.covers``); every field but
    ``market`` is null without a compute time."""
    out = {'market': 'NYSE', 'date': None, 'state': None, 'as_of': None}
    t = when(read.get('at')) if isinstance(read, dict) else None
    if t is None:
        return out
    day, state = session_state(t)
    out.update(date=day, state=state, as_of=regime._iso(t))
    return out


RATE_TENOR = '10Y'


def rates(read: dict | None) -> dict | None:
    """The Treasury reference of the Desk strip (#122 item 3): the 10-year par yield and its change in basis points,
    always with the record's quote date (``observed_date``), the date it is compared with (``comparison_date``), its
    daily period and its ``status`` and reason, whether or not a change exists: the strip never shows a bare change.
    ``retrieval_error`` is the served month's failed retrieval only (``rates.retrieval_error``), never an older one.
    Daily data, the latest published record, never intraday (``intraday: false``). ``label`` is that whole line in
    words. Null without a read or without ``rates``."""
    r = read.get('rates') if isinstance(read, dict) else None
    if not isinstance(r, dict):
        return None
    ten = next((p for p in r.get('curve') or [] if isinstance(p, dict) and p.get('tenor') == RATE_TENOR), {})
    y = ten.get('yield_pct') if isinstance(ten.get('yield_pct'), (int, float)) else None
    prev = r.get('previous') if isinstance(r.get('previous'), dict) else {}
    chg = (prev.get('change_bp') or {}).get(RATE_TENOR)
    chg = chg if isinstance(chg, (int, float)) and not isinstance(chg, bool) else None
    observed = clip(r.get('observed_date') or r.get('as_of'), 10)
    compared = clip(r.get('comparison_date') or prev.get('as_of'), 10)
    status = clip(r.get('status'), 20) or 'missing'
    value = f'{y:.2f}%' if y is not None else 'unavailable'
    change = (f"{chg:+.1f} bp vs {compared}" if chg is not None and compared else 'no daily change')
    label = (f"US Treasury {RATE_TENOR} {value}, {change}; daily, latest published {observed or 'date unavailable'}; {status}")
    return {'tenor': RATE_TENOR, 'yield_pct': y, 'change_bp': chg, 'observed_date': observed, 'comparison_date': compared,
            'period': 'daily', 'intraday': False, 'publication': 'latest published', 'status': status,
            'status_reason': clip(r.get('status_reason'), 300), 'expected_date': clip(r.get('expected_date'), 10),
            'retrieved_at': clip(r.get('retrieved_at'), 40), 'retrieval_error': clip(r.get('retrieval_error'), 200),
            'source': clip(r.get('source'), 40), 'label': label}


def build(read: dict | None, brief: dict | None, now: datetime, stale_after_s: float, job_error: str | None = None) -> dict:
    """``{facts, analyst, observed_session, rates}``. ``rates`` (additive, #122) is the strip's Treasury reference with
    its dates and status always present (``rates``)."""
    return {'facts': facts(read, now, stale_after_s, job_error), 'analyst': analyst_brief(brief, now),
            'observed_session': observed_session(read), 'rates': rates(read)}


def macro_tilt(read: dict | None = None, overlay: dict | None = None) -> dict | None:
    """The Polymarket macro tilt overlay vector for the session (deterministic prediction market consensus)."""
    if overlay is not None:
        return overlay
    if isinstance(read, dict) and 'macro_tilt' in read:
        return read['macro_tilt']
    from lab.predmarkets import polymarket_tilt
    return polymarket_tilt.macro_tilt_overlay()


def with_macro_tilt(summary: dict, overlay: dict | None = None) -> dict:
    """A copy of ``summary`` with the prediction market ``macro_tilt`` attached."""
    return {**summary, 'macro_tilt': overlay if overlay is not None else macro_tilt()}

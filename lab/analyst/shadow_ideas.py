"""Shadow AI ideas (owner, 2026-11-03, ADR 0033): ideas the model writes, recorded and scored, never traded.

Measurement only. Nothing here sizes, books or sends an order, and nothing reads this file to trade: ``lab.trading.live`` reads
``analyst/ideas.json`` (``lab.analyst.documents.save``), which this module never writes. Not evidence until a pre-registered
experiment says so (AGENTS.md).

Records, append-only in the live state dir: ``shadow_ideas.jsonl`` when the job writes an idea, ``shadow_idea_scores.jsonl``
once its outcome is known. The trade is hypothetical and uses ``lab.analyst.vetoes.score``, the veto scorer: stop, target or
``HORIZON_SESSIONS`` closes, on closes only, after stressed costs. Unlike a veto it has no price at decision time, so it
enters at the **first close completed after** ``decided_at``. That is later and worse than the moment of writing, and it
stops a model getting credit for a move already in the news it read. ``excess_pct`` compares the same dates with SPY,
because a long idea in a rising market looks good by itself.

Earnings (#2521): each idea is tagged at record time with ``spans_earnings``, true when its symbol reports inside the
idea's horizon (``lab.calendars.earnings``, Nasdaq's calendar), so an earnings bet is scored apart from a drift trade.
``None`` means unknown (the calendar read failed or does not cover the horizon); an idea written before the tag has no
key and is unknown too, never "no report". The tag is measurement only: it changes no verdict, size, stop or cap.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

from lab.analyst import vetoes

FILE, SCORES = 'shadow_ideas.jsonl', 'shadow_idea_scores.jsonl'
SHOWN = 10
BASIS = 'shadow: hypothetical, never sized or sent; entry at the first close after the idea'
POPULATION = ('every idea recorded, approved or vetoed, scored at the next close whether or not it was booked '
              '(not the AI-ideas scorecard, which covers booked ideas only)')
BENCHMARK = 'SPY'
CALL_KEYS = ('run_id', 'prompt_version', 'prompt_hash')  # the call that wrote an idea (#2483)
EARNINGS_GROUPS = {True: 'spanning', False: 'not_spanning', None: 'unknown'}  # summary's ``by_earnings`` keys (#2521)
EARNINGS_BASIS = ('approved ideas scored, by whether the symbol reported inside the horizon (tagged when the idea was '
                  'recorded); unknown: the calendar read failed, or the idea predates the tag')


def _state(state_dir=None) -> Path:
    if state_dir is not None:
        return Path(state_dir)
    from lab.trading import live
    return Path(live.STATE_DIR)


def _lines(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _append(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.writelines(json.dumps(r, default=str) + '\n' for r in rows)


def read(state_dir=None) -> tuple[list[dict], dict[str, dict]]:
    """(ideas, scores by idea id). The first score of an idea is its score."""
    state = _state(state_dir)
    scores: dict[str, dict] = {}
    for s in _lines(state / SCORES):
        scores.setdefault(s.get('idea_id'), s)
    return _lines(state / FILE), scores


def open_positions(state_dir=None) -> list[dict]:
    """The ideas not yet scored, as ``{symbol, side}``: the job does not record a second one while one is open, so the
    record counts separate calls and not one view repeated daily."""
    ideas, scores = read(state_dir)
    return [{'symbol': i.get('symbol'), 'side': i.get('side')} for i in ideas if i.get('id') not in scores]


def horizon_close(now: datetime) -> datetime | None:
    """The latest close an idea written at ``now`` can be held to: the ``HORIZON_SESSIONS``-th NYSE close after its entry
    (the first close after ``now``, as ``first_close_after`` takes it). None when the NYSE calendar does not cover it."""
    d, closes = now.astimezone(vetoes.NY).date(), 0
    for _ in range(4 * vetoes.HORIZON_SESSIONS + 15):
        close = vetoes._close_time(d)
        if close is None:
            return None
        if vetoes._nyse_open(d) and close > now:
            closes += 1
            if closes > vetoes.HORIZON_SESSIONS:
                return close
        d += timedelta(days=1)
    return None


def _spans(report: dict, start: datetime, end: datetime) -> bool:
    """True when ``report`` ({date, when, eps}) can come out after ``start`` and before the close ``end``. A report with an
    actual EPS is already out. Without a stated timing the whole day counts, so an unknown time is never read as outside."""
    if report.get('eps') is not None:
        return False
    day = datetime.fromisoformat(report['date']).date()
    first, last = datetime.combine(day, dtime(0), vetoes.NY), datetime.combine(day, dtime(23, 59, 59), vetoes.NY)
    if report.get('when') == 'before the open':
        last = datetime.combine(day, dtime(9, 30), vetoes.NY)
    elif report.get('when') == 'after the close':
        first = vetoes._close_time(day) or datetime.combine(day, dtime(16), vetoes.NY)
    return last > start and first < end


def earnings_tags(symbols: list[str], now: datetime, fetch=None) -> dict[str, dict]:
    """``{symbol: {'spans_earnings': True | False | None, 'earnings_report': {...}}}`` for ideas written at ``now``: True
    when the symbol reports inside the horizon (``horizon_close``), False when the calendar read every day of it and it
    does not, None (unknown, with the reason) when a day failed, the calendar does not cover the horizon or the symbol
    could not be looked up. Every symbol is looked up, ``MAX_SYMBOLS`` at a time, and a report that is already out or
    not inside (one this morning) is looked past for a later one (#2599). ``fetch`` reads one calendar date
    (``lab.calendars.earnings._fetch``); tests pass a fake one."""
    from lab.calendars import earnings as cal
    end = horizon_close(now)
    if end is None:
        return {s: {'spans_earnings': None, 'earnings_report': {'error': 'NYSE calendar does not cover the horizon'}} for s in symbols}
    last = end.astimezone(vetoes.NY).date()
    pending = sorted({str(s).strip().upper() for s in symbols} - {''})
    inside: dict[str, dict] = {}
    looked: set[str] = set()
    failed: set[str] = set()
    start, at = cal.et_today(now), now
    while pending and start <= last:
        passed = {}  # symbol -> the date of a report that is not inside the horizon, with days of it left after
        for k in range(0, len(pending), cal.MAX_SYMBOLS):
            chunk = pending[k:k + cal.MAX_SYMBOLS]
            got = cal.earnings(','.join(chunk), days=(last - start).days, now=at, fetch=fetch)
            failed.update(got.get('failed_dates') or [])
            looked.update(chunk)
            for s in chunk:
                r = (got.get('reports') or {}).get(s)
                if r and _spans(r, now, end):
                    inside[s] = r
                elif r and date.fromisoformat(r['date']) < last:
                    passed[s] = date.fromisoformat(r['date'])
        if not passed:
            break
        start = min(passed.values()) + timedelta(days=1)
        at, pending = datetime.combine(start, dtime(12), vetoes.NY), sorted(passed)
    out = {}
    for s in symbols:
        key = str(s).strip().upper()
        r = inside.get(key)
        if r:
            out[s] = {'spans_earnings': True, 'earnings_report': {'date': r['date'], 'when': r.get('when'), 'source': r.get('source') or cal.SOURCE}}
        elif key not in looked:
            out[s] = {'spans_earnings': None, 'earnings_report': {'error': 'the symbol was not looked up', 'source': cal.SOURCE}}
        elif failed:
            out[s] = {'spans_earnings': None, 'earnings_report': {'error': f'calendar read failed for {", ".join(sorted(failed))[:80]}', 'source': cal.SOURCE}}
        else:
            out[s] = {'spans_earnings': False, 'earnings_report': {'source': cal.SOURCE, 'through': end.isoformat()}}
    return out


def record(items: list[dict], model: str | None, now: datetime, state_dir=None, call: dict | None = None,
           tags: dict[str, dict] | None = None, context: dict | None = None) -> int:
    """Append cleaned ideas (``lab.analyst.documents._idea``), skipping any symbol and side already open. Returns how many.
    ``call`` (``run_id``, ``prompt_version``, ``prompt_hash``) links each row to the call that wrote it: its answer in
    ``job_runs`` and its inputs in ``llm_prompts`` (#2483), so a scored idea can be traced back to what the model read.
    ``tags`` (``earnings_tags``) gives each symbol's ``spans_earnings``; a symbol without one is recorded unknown (None).
    ``context`` (``regime``, ``triggers``): what the run saw, so ``lab.analyst.recall`` can match later runs on it (#2763)."""
    held = {(p['symbol'], p['side']) for p in open_positions(state_dir)}
    rows = []
    for i in items:
        key = (i.get('symbol'), i.get('side'))
        if key in held:
            continue
        held.add(key)
        rows.append({'schema': 1, 'type': 'shadow_idea', 'id': f"sh-{now.date().isoformat()}-{i['symbol']}-{i['side']}".replace('/', ''),
                     'decided_at': now.isoformat(timespec='seconds'), 'symbol': i['symbol'], 'side': i['side'],
                     'thesis': i.get('thesis'), 'bear_case': i.get('bear_case'), 'verdict': (i.get('risk_check') or {}).get('verdict'),
                     'reason': (i.get('risk_check') or {}).get('reason'), 'stop_pct': i.get('stop_pct'), 'target_pct': i.get('target_pct'),
                     'conviction': i.get('conviction'), 'sources': i.get('sources') or [], 'horizon_sessions': vetoes.HORIZON_SESSIONS,
                     'cost_model': vetoes.cost_model(i['symbol']), 'model': model, 'basis': BASIS,
                     **{k: (call or {}).get(k) for k in CALL_KEYS},
                     'regime': (context or {}).get('regime'), 'triggers': list((context or {}).get('triggers') or []),
                     **((tags or {}).get(i['symbol']) or {'spans_earnings': None, 'earnings_report': None})})
    if rows:
        _append(_state(state_dir) / FILE, rows)
    return len(rows)


def first_close_after(idea: dict, closes, now: datetime) -> dict | None:
    """The first close completed after the idea (``decided_at``, on ``symbol``'s calendar) and not after ``now``, as a
    ``reference``, or None while there is none. ``lab.ratings.scorecard`` enters ratings and Street calls with it."""
    start, cal = vetoes._when(idea.get('decided_at')), vetoes.calendar_of(idea)
    if start is None:
        return None
    for day, value in closes:
        end = vetoes.bar_close_time(cal, day)
        if end is not None and start < end <= now and vetoes._num(value):
            return {'price': float(value), 'as_of': end.isoformat(), 'source': 'first close after the idea'}
    return None


def _on(closes, iso: str | None) -> float | None:
    """The close on the date of ``iso`` (a date or a time), or None."""
    day = str(iso or '')[:10]
    for d, value in closes:
        if str(getattr(d, 'date', lambda: d)()) == day and vetoes._num(value):
            return float(value)
    return None


def score_due(bars, now: datetime | None = None, state_dir=None) -> dict:
    """Score every open idea whose outcome is known and append the scores. ``bars(symbol)`` gives daily bars with a
    ``close`` column (``lab.data.loaders.bars``); a symbol whose bars fail stays pending and is counted."""
    from lab.analyst.review_calls import bars_symbol
    now = now or datetime.now(timezone.utc)
    ideas, scores = read(state_dir)
    rows, pending, failed, cache = [], 0, [], {}

    def closes_of(symbol):
        if symbol not in cache:
            try:
                df = bars(bars_symbol(symbol))
                cache[symbol] = list(zip(df.index, df['close']))
            except Exception as e:  # noqa: BLE001 - that symbol stays pending
                cache[symbol] = None
                failed.append(f'{symbol}: {type(e).__name__}')
        return cache[symbol]

    for idea in ideas:
        if idea.get('id') in scores:
            continue
        closes = closes_of(idea.get('symbol'))
        reference = first_close_after(idea, closes, now) if closes else None
        result = vetoes.score({**idea, 'veto_id': idea.get('id'), 'reference': reference}, closes, now) if reference else None
        if not result or result.get('status') != 'scored':
            pending += 1
            continue
        sign = 1 if idea.get('side') == 'long' else -1
        bench = closes_of(BENCHMARK) or []
        a, b = _on(bench, reference['as_of']), _on(bench, result['exit']['date'])
        bench_pct = round((b / a - 1) * 100, 3) if a and b else None
        rows.append({'schema': 1, 'type': 'shadow_score', 'idea_id': idea.get('id'), 'scored_at': now.isoformat(timespec='seconds'),
                     'entry': reference, 'exit': result['exit'], 'gross_return_pct': result['gross_return_pct'], 'costs_pct': result['costs_pct'],
                     'return_pct': result['return_pct'], 'benchmark_pct': bench_pct,
                     'excess_pct': round(result['return_pct'] - sign * bench_pct, 3) if bench_pct is not None else None, 'basis': BASIS})
    if rows:
        _append(_state(state_dir) / SCORES, rows)
    return {'scored': len(rows), 'pending': pending, 'bars_failed': failed[:10]}


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 3) if xs else None


def _group(scored: list[dict]) -> dict:
    returns = [s['return_pct'] for s in scored if isinstance(s.get('return_pct'), (int, float))]
    return {'scored': len(scored), 'wins': sum(r > 0 for r in returns), 'mean_return_pct': _mean(returns),
            'mean_excess_pct': _mean([s['excess_pct'] for s in scored if isinstance(s.get('excess_pct'), (int, float))])}


def summary(state_dir=None) -> dict:
    """What Research shows: the counts, the approved ideas' scored results apart from the vetoed ones', the same split by
    whether the horizon spans an earnings report (``by_earnings``, #2521), the newest rows; ``population`` says which ideas
    it covers (every one, booked or not), apart from the booked-only scorecard."""
    ideas, scores = read(state_dir)
    done = [(i, scores[i.get('id')]) for i in ideas if i.get('id') in scores]
    approved = [s for i, s in done if i.get('verdict') == 'approve']
    by_earnings = {name: _group([s for i, s in done if i.get('verdict') == 'approve' and i.get('spans_earnings') is tag])
                   for tag, name in EARNINGS_GROUPS.items()}
    vetoed = [s for i, s in done if i.get('verdict') != 'approve']
    returns = [s['return_pct'] for s in approved if isinstance(s.get('return_pct'), (int, float))]
    excess = [s['excess_pct'] for s in approved if isinstance(s.get('excess_pct'), (int, float))]
    newest = sorted(ideas, key=lambda i: str(i.get('decided_at') or ''), reverse=True)[:SHOWN]
    rows = [{k: i.get(k) for k in ('id', 'decided_at', 'symbol', 'side', 'thesis', 'verdict', 'stop_pct', 'target_pct', 'model',
                                   'spans_earnings')}
            | {'status': 'scored' if i.get('id') in scores else 'open', 'return_pct': (scores.get(i.get('id')) or {}).get('return_pct'),
               'excess_pct': (scores.get(i.get('id')) or {}).get('excess_pct'), 'exit': ((scores.get(i.get('id')) or {}).get('exit') or {}).get('reason')}
            for i in newest]
    return {'n': len(ideas), 'open': len(ideas) - len(done), 'scored': len(approved), 'wins': sum(r > 0 for r in returns),
            'mean_return_pct': _mean(returns), 'mean_excess_pct': _mean(excess),
            'vetoed_scored': len(vetoed), 'vetoed_mean_return_pct': _mean([s['return_pct'] for s in vetoed if isinstance(s.get('return_pct'), (int, float))]),
            'by_earnings': {**by_earnings, 'basis': EARNINGS_BASIS}, 'rows': rows, 'population': POPULATION, 'basis': BASIS}

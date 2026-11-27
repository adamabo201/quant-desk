"""Desk brief job (docs/routines/desk-analyst.md): the desk brief and its market read, in-service, one capped call.

The claude.ai cloud routine that posted the brief stopped on 2026-10-29 (#1588); this job replaces its brief and
market read inside the service, under ``common.run_job``'s guard rails (one call per run, ``max_tokens`` capped, the
daily USD breaker ``LAB_DAILY_LLM_BUDGET_USD``, every run a ``job_runs`` row). The provider is the default chain of
``common.LLMConfig.from_env``: Gemini (``common.GEMINI_MODEL``) when ``GEMINI_API_KEY`` is set and no Anthropic key is.

1. **Inputs** (``load``): the service's own ``/api/desk`` and ``/api/market_read`` over loopback
   (``http://127.0.0.1:$PORT``, ``DESK_ANALYST_TOKEN``), cut to a bounded digest (``digest``). The model has no web
   access: every claim must come from that digest. Sources are numbered by the job, not the model: 1 is the desk
   snapshot, 2 the market read, then the desk's own ranked news (with their URLs, outlets and publish times; a story
   older than ``NEWS_MAX_AGE_HOURS`` or without a time is cut and counted in ``news_dropped``, #2218). ``upcoming_catalysts`` adds what
   is coming (#2021): the next earnings within ``CATALYST_DAYS`` of held names and of the big names in the ranked news
   (Nasdaq's free calendar, ``lab.calendars.earnings.earnings``), the next ``MACRO_N`` macro releases and the next ``IPO_N``
   IPOs of at least $1bn (``intel.calendar``), each in ET and Israel time with its days away; dates the calendar could not read are named in
   ``failed``, never shown as "nothing due". ``run`` adds the brief's own last lessons with what followed
   (``lab.analyst.recall.lessons``, a read of the desk database, #2763): evidence in the same call, never a rule. The
   count is logged as ``recalled: n`` on the run's ``acted`` row; a recall that fails is named there and the brief runs
   without it (#3292).
2. **Answer**: JSON ``{headline, sentiment, summary, points: [{title, detail, refs}], standouts, watch, our_book,
   lesson}``. ``check`` refuses a malformed answer (no JSON, a sentiment outside ``lab.desk.brief``'s enum, no point) and
   drops every point that cites no known source: no claim without its input.
3. **Store**: the same path as ``POST /api/inbox?kind=brief`` (``lab.analyst.documents.validate`` with the evidence check,
   ``require_receipt``, ``save``, one ``activity`` row), so the brief is what the Desk and Markets pages read and the
   "Desk analyst routine" source row turns fresh. The receipt is built here from the inputs (held positions as
   ``position:<SYM>`` evidence). With ``--apply`` (CLI) or in the scheduler only; a dry run logs to ``job_runs``.

The job posts no ideas and no reviews: those feed the AI-ideas sleeve (``lab/analyst/documents.py``, a money path) and stay
with an owner-approved routine. CLI: ``python -m ops.jobs.desk_brief [--input digest.json] [--apply]``.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.analyst import recall
from ops.jobs import common

JOB = 'desk_brief'
MAX_TOKENS = 3072            # a brief is ~1k tokens; Gemini counts its thinking in the same budget
NEWS_N, POSITIONS_N, DIGEST_MAX = 15, 25, 24000
CATALYST_DAYS, EARNINGS_N, MACRO_N = 21, 7, 3   # upcoming_catalysts: at most 10 rows (#2021)
IPO_N = 2   # and the next large IPOs (``kind: 'ipo'`` calendar rows, lab/calendars/ipos.py), outside the macro count (#3054)
NEWS_MAX_AGE_HOURS = 72   # a story older than this never reaches the prompt (#2218); analyst-view.js STALE_NEWS_MS
ET, ISRAEL = ZoneInfo('America/New_York'), ZoneInfo('Asia/Jerusalem')
SENTIMENTS = ('Risk-on', 'Risk-off', 'Mixed', 'Fearful', 'Cautious', 'Balanced', 'Confident', 'Complacent',
              'Euphoric', 'Split', 'Unknown')   # lab.desk.brief.TAPES + MOODS + UNKNOWN (test_desk_brief checks they match)
SYSTEM = ('You are the desk analyst of a paper/demo trading desk (docs/product/analyst-playbook.md), writing for its owner, who follows US large caps. '
          'Write the desk brief and its market read from the data given and nothing else: you have no other source. '
          'In this order: the market call; our held positions; the largest companies reporting earnings or moving '
          '(the "earnings" list and big-name news, such as Apple, Microsoft, Nvidia, Palantir); then macro and the '
          'regime by its drivers; the nearest upcoming catalysts that touch our book or a big name (their ET and Israel '
          'times, days away); what would change the view. Only companies a large-cap investor follows; never a '
          'smaller name we do not hold. Say plainly when a large report is due and when the data has no result for it yet. Every '
          'point cites the numbered sources it rests on, in refs and not in the text; a claim you cannot cite is left '
          'out. No trade instructions. Answer one JSON object only.')
TEMPLATE = ('Answer {"headline": "<=140 chars, the call", "sentiment": one of %s ("Unknown" when the '
            'data\'s tape is Unknown and it gives no stock mood; never guess a word), "summary": "<=450 chars: the market '
            'read, regime and its drivers", "points": [{"title": "...", "detail": "<=300 chars", "refs": [n, ...]}] '
            '(2 to 5 points, each with at least one ref), "standouts": [{"symbol": "...", "why": "..."}], "watch": '
            '[{"what": "...", "when": "ISO time or date from the data", "why": "..."}], "our_book": "<=600 chars: what '
            'the held positions mean today", "lesson": "<=300 chars: what the data says the desk should learn"}.')
RECALL_TITLE = 'Your last lessons and what followed'  # lab.analyst.recall.lessons, inside this one call (#2763)
PROMPT_VERSION = hashlib.sha1((SYSTEM + TEMPLATE + f'news<={NEWS_MAX_AGE_HOURS}h' + RECALL_TITLE).encode()).hexdigest()[:10]

BRIEF_SCHEMA = {
    'type': 'json_schema',
    'json_schema': {
        'name': 'desk_brief',
        'strict': True,
        'schema': {
            'type': 'object',
            'properties': {
                'headline': {'type': 'string'},
                'sentiment': {'type': 'string', 'enum': list(SENTIMENTS)},
                'summary': {'type': 'string'},
                'points': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'title': {'type': 'string'},
                            'detail': {'type': 'string'},
                            'refs': {'type': 'array', 'items': {'type': 'integer'}},
                        },
                        'required': ['title', 'detail', 'refs'],
                        'additionalProperties': False,
                    },
                },
                'standouts': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'symbol': {'type': 'string'},
                            'why': {'type': 'string'},
                        },
                        'required': ['symbol', 'why'],
                        'additionalProperties': False,
                    },
                },
                'watch': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'what': {'type': 'string'},
                            'when': {'type': 'string'},
                            'why': {'type': 'string'},
                        },
                        'required': ['what', 'when', 'why'],
                        'additionalProperties': False,
                    },
                },
                'our_book': {'type': 'string'},
                'lesson': {'type': 'string'},
            },
            'required': ['headline', 'sentiment', 'summary', 'points', 'standouts', 'watch', 'our_book', 'lesson'],
            'additionalProperties': False,
        },
    },
}


NEWS_ERRORS = {'news_error': 'market news', 'news_watch_error': 'held and big-name news'}   # lab.desk.intel.run (#2027)


def news_unavailable(intel: dict) -> dict:
    """``{'news_unavailable': {news_error, news_watch_error}}`` when ``lab.desk.intel.run`` could not read a news feed, else
    ``{}``: a failed read must reach the model as "unavailable", never as an empty "no news" list."""
    errors = {k: str(intel[k])[:80] for k in NEWS_ERRORS if intel.get(k)}
    return {'news_unavailable': errors} if errors else {}


def news_line(inputs: dict) -> str:
    """The prompt's "news unavailable" line for ``inputs['news_unavailable']``, or ''."""
    errors = inputs.get('news_unavailable') or {}
    if not errors:
        return ''
    failed = '; '.join(f'{NEWS_ERRORS.get(k, k)}: {v}' for k, v in errors.items())
    return (f'NEWS UNAVAILABLE: the desk could not read its news feed ({failed}), so the news here is incomplete or '
            'missing. A story that is not here may still have happened: say the news is unavailable and never read '
            'its absence as "no news".\n')


def _cut(x, depth: int = 0):
    """A bounded copy: strings at 240 characters, lists at 8 items, dicts at 30 keys, nesting at 4 levels."""
    if isinstance(x, str):
        return x[:240]
    if isinstance(x, list):
        return [_cut(v, depth + 1) for v in x[:8]] if depth < 4 else f'[{len(x)} items]'
    if isinstance(x, dict):
        return {k: _cut(v, depth + 1) for k, v in list(x.items())[:30]} if depth < 4 else '{...}'
    return x


def rank_news(rows: list, held: set[str]) -> list[dict]:
    """The news a large-cap reader wants: what we hold, then the big names, then macro (no ticker), each group by the
    story's ``importance`` (``lab.desk.intel.run``), then in the feed's order: a Sunday governance story about Nvidia is not
    cut by fifteen newer Monday headlines. Other companies never reach the model (owner, 2026-11-04: nobody cares
    about them)."""
    from lab.desk.intel import BIG_NAMES
    big, tiers = set(BIG_NAMES), ([], [], [])
    for row in rows:
        if not isinstance(row, dict) or not row.get('headline'):
            continue
        symbols = {str(s).upper() for s in row.get('symbols') or []}
        if symbols & held or row.get('held'):
            tiers[0].append(row)
        elif symbols & big:
            tiers[1].append(row)
        elif not symbols:
            tiers[2].append(row)
    def importance(row: dict) -> int:
        v = row.get('importance')
        return v if isinstance(v, int) and not isinstance(v, bool) else 0
    return [row for tier in tiers for row in sorted(tier, key=lambda r: -importance(r))]


def fresh_news(rows: list, now: datetime) -> tuple[list[dict], dict]:
    """``rows`` published within ``NEWS_MAX_AGE_HOURS`` of ``now``, in their order, and ``{too_old, no_time}``: how many
    were cut. A story with no readable ``at`` is cut too: nothing proves it is fresh (#2218: a stale story was cited)."""
    from lab.desk.regime import _when
    kept, dropped = [], {'too_old': 0, 'no_time': 0}
    for row in rows:
        at = _when(row.get('at')) if row.get('at') else None
        if at is None:
            dropped['no_time'] += 1
        elif now - at > timedelta(hours=NEWS_MAX_AGE_HOURS):
            dropped['too_old'] += 1
        else:
            kept.append(row)
    return kept, dropped


def catalyst_symbols(desk: dict) -> list[str]:
    """Whose next earnings the brief looks up: the held stocks and ETFs (no crypto), then the big names in the ranked
    news, in that order."""
    from lab.desk.intel import BIG_NAMES
    acc = desk.get('accounts') or {}
    held = [str(p['symbol']).upper() for p in acc.get('alpaca_positions') or []
            if isinstance(p, dict) and p.get('symbol') and p.get('asset_class') != 'crypto' and '/' not in str(p['symbol'])]
    intel = desk.get('intel') if isinstance(desk.get('intel'), dict) else {}
    big = set(BIG_NAMES)
    named = [str(s).upper() for row in rank_news(intel.get('news') or [], set(held))[:NEWS_N]
             for s in row.get('symbols') or [] if str(s).upper() in big]
    return list(dict.fromkeys(held + named))


def _times(at: datetime, timing: str | None = None) -> tuple[str, str]:
    """``at`` (aware) in ET and Israel time; an earnings ``timing`` keeps only the bound it gives (after 16:00 ET)."""
    et, il = at.astimezone(ET), at.astimezone(ISRAEL)
    if timing in ('before the open', 'after the close'):
        word = 'before' if timing == 'before the open' else 'after'
        return f'{et:%a %Y-%m-%d} {timing} ({et:%H:%M} ET)', f'{il:%a %Y-%m-%d} {word} {il:%H:%M} Israel'
    if timing == 'date only':
        return f'{et:%a %Y-%m-%d}, time not given', f'{et:%a %Y-%m-%d}, time not given'
    return f'{et:%a %Y-%m-%d %H:%M} ET', f'{il:%a %Y-%m-%d %H:%M} Israel'


def upcoming_catalysts(reports: dict | None, calendar_rows: list | None, now: datetime, held: set[str],
                       error: str | None = None, calendar_error: str | None = None) -> dict:
    """``{rows, window_days, failed, ...}``: at most ``EARNINGS_N`` next earnings (``reports`` is
    ``lab.calendars.earnings.earnings``'s answer) and the next ``MACRO_N`` macro releases (``intel.calendar`` rows), by
    time, each with ``et``, ``israel`` and ``days`` (ET calendar days from ``now``), and the next ``IPO_N`` large IPOs (calendar rows
    of ``kind: 'ipo'``, served as ``kind: 'ipo'`` with the deal in ``reference``). ``failed`` names the dates the
    earnings calendar could not read, ``earnings_error``/``macro_error`` a read that failed outright: a name missing
    then is unknown, not clear."""
    from lab.calendars import earnings as earnings_calendar
    today = now.astimezone(ET).date()
    rows = []
    for r in ((reports or {}).get('reports') or {}).values():
        try:
            day = datetime.strptime(str(r.get('date')), '%Y-%m-%d').date()
        except ValueError:
            continue
        timing = r.get('when') or 'date only'
        anchor = datetime.combine(day, time(16, 0) if timing == 'after the close' else time(9, 30), ET)
        et, il = _times(anchor, timing)
        row = {'kind': 'earnings', 'symbol': r.get('symbol'), 'why': 'held' if r.get('symbol') in held else 'in the news',
               'et': et, 'israel': il, 'days': (day - today).days,
               'status': earnings_calendar.report_status(day.isoformat(), r.get('when'), now, r.get('eps'))}
        if r.get('eps_forecast') is not None:
            row['eps_forecast'] = r['eps_forecast']
        rows.append((anchor, row))
    rows = sorted(rows, key=lambda x: (x[0], x[1]['why'] != 'held', str(x[1]['symbol'])))[:EARNINGS_N]
    macro = []
    for c in calendar_rows or []:
        try:
            at = datetime.fromisoformat(str(c.get('at')).replace('Z', '+00:00'))
        except ValueError:
            continue
        ipo = c.get('kind') == 'ipo'  # a listing day, not a time: it stays through that New York day
        if at.tzinfo is None or (at < now and not (ipo and at.astimezone(ET).date() == today)):
            continue
        et, il = _times(at, 'date only') if ipo else _times(at)
        row = {'kind': 'ipo' if ipo else 'macro', 'what': str(c.get('label') or '')[:60], 'et': et, 'israel': il,
               'days': (at.astimezone(ET).date() - today).days, 'source': c.get('source')}
        if c.get('central'):
            row['central'] = str(c['central'])[:60]
        if ipo and c.get('reference'):
            row['reference'] = str(c['reference'])[:120]
        macro.append((at, row))
    macro = sorted(macro, key=lambda x: x[0])
    macro = [x for x in macro if x[1]['kind'] == 'macro'][:MACRO_N] + [x for x in macro if x[1]['kind'] == 'ipo'][:IPO_N]
    out = {'rows': [row for _, row in sorted(rows + macro, key=lambda x: x[0])],
           'window_days': CATALYST_DAYS, 'failed': list((reports or {}).get('failed_dates') or [])}
    none = (reports or {}).get('none_within_days') or []
    if none and not out['failed'] and not error:   # with a date unread, a name not found is unknown, not clear
        out['no_report_within_window'] = none[:10]
    if error:
        out['earnings_error'] = error
    if calendar_error or calendar_rows is None:
        out['macro_error'] = calendar_error or 'calendar not served'
    return out


def digest(desk: dict, market_read: dict | None, now: datetime, earnings: dict | None = None,
           tokenized_signals: dict | None = None, catalysts: dict | None = None) -> dict:
    """``{at, positions, tape, market_read, screeners, sources}``: what the prompt shows, and the numbered sources."""
    acc = desk.get('accounts') or {}
    positions = [{k: p.get(k) for k in ('symbol', 'qty', 'side', 'current_price', 'avg_entry_price', 'market_value',
                                        'unrealized_plpc') if p.get(k) is not None}
                 for p in (acc.get('alpaca_positions') or [])[:POSITIONS_N] if isinstance(p, dict) and p.get('symbol')]
    intel = desk.get('intel') if isinstance(desk.get('intel'), dict) else {}
    at = common.iso_z(now)
    sources = [{'n': 1, 'headline': f'Desk snapshot (/api/desk) at {at}', 'url': None}]
    if market_read:
        sources.append({'n': 2, 'headline': f'Desk market read (/api/market_read) at {market_read.get("at") or at}',
                        'url': None})
    if earnings and earnings.get('rows'):
        sources.append({'n': 0, 'headline': earnings.get('source') or 'Earnings calendar', 'url': earnings.get('url')})
    if catalysts and catalysts.get('rows'):
        sources.append({'n': 0, 'headline': f'Upcoming catalysts at {at}: Nasdaq earnings calendar (next '
                                            f'{CATALYST_DAYS} days) and the official macro release schedule', 'url': None})
    if tokenized_signals and tokenized_signals.get('signals'):
        try:
            from lab.scanners import tokenized
            bullet = tokenized.format_brief_bullet(tokenized_signals)
            if bullet:
                sources.append({'n': 0, 'headline': bullet, 'url': None})
        except Exception:
            pass
    held = {str(p['symbol']).upper() for p in positions}
    news, dropped = fresh_news(rank_news(intel.get('news') or [], held), now)
    for row in news[:NEWS_N]:
        if isinstance(row, dict) and row.get('headline'):
            url = row.get('url') if str(row.get('url') or '').startswith('https://') else None
            sources.append({'n': 0, 'headline': str(row['headline'])[:300], 'url': url,
                            'at': row.get('at'), 'source': row.get('source')})
    for k, s in enumerate(sources):   # renumber densely: 1, 2 (when present), then the news
        s['n'] = k + 1
    screeners = {k: _cut(v) for k, v in intel.items() if k not in ('news',) and isinstance(v, list)}
    return {'at': at, **news_unavailable(intel), 'news_dropped': dropped, 'positions': positions, 'tape': intel.get('sentiment'), 'session': intel.get('session'),
            'market_read': _cut({k: v for k, v in (market_read or {}).items() if k != 'session_summary'}),
            'screeners': screeners, 'earnings': (earnings or {}).get('rows') or [],
            'tokenized_gaps': tokenized_signals.get('signals') if isinstance(tokenized_signals, dict) else None,
            **({'upcoming_catalysts': catalysts} if catalysts is not None else {}),
            'sources': sources}


def load(base: str | None = None, now: datetime | None = None) -> dict:
    base = base or f"http://127.0.0.1:{os.environ.get('PORT', '8080')}"
    desk = common.get_json(base + '/api/desk')
    try:
        read = common.get_json(base + '/api/market_read')
    except Exception:   # the read is optional: the brief then cites the desk snapshot and news only
        read = None
    now = now or datetime.now(timezone.utc)
    try:
        from lab.calendars import earnings as earnings_calendar
        earnings = earnings_calendar.window(now)
    except Exception:  # the calendar is optional: the brief then rests on the desk and its news
        earnings = None
    try:
        from lab.scanners import tokenized
        tokenized_signals = tokenized.gap_signals(now=now) if tokenized.is_overnight(now) else None
    except Exception:
        tokenized_signals = None
    desk = desk if isinstance(desk, dict) else {}
    # A body with no ``at`` is no read: the service's answer before the job's first read (``pending``) or after it
    # failed (``error``), never cited as a source (#3667)
    read = read if isinstance(read, dict) and read.get('at') else None
    return digest(desk, read, now, earnings,
                  tokenized_signals=tokenized_signals, catalysts=load_catalysts(desk, now))


def load_catalysts(desk: dict, now: datetime, fetch=None) -> dict:
    """``upcoming_catalysts`` for ``desk``: one Nasdaq read per date (cached ``lab.calendars.earnings.TTL``); after the
    first failed date the rest fail at once (named in ``failed``) rather than wait on a calendar that is down."""
    from lab.calendars import earnings as earnings_calendar
    down: list[str] = []

    def guarded(day: str) -> list[dict]:
        if down:
            raise OSError('Nasdaq calendar failed earlier in this run')
        try:
            return (fetch or earnings_calendar._fetch)(day)
        except Exception:
            down.append(day)
            raise
    intel = desk.get('intel') if isinstance(desk.get('intel'), dict) else {}
    symbols = catalyst_symbols(desk)
    held = {str(p.get('symbol')).upper() for p in ((desk.get('accounts') or {}).get('alpaca_positions') or [])
            if isinstance(p, dict)}
    reports, error = None, None
    try:   # in batches of the endpoint's MAX_SYMBOLS: the dates are cached, so a second batch costs no request
        for k in range(0, len(symbols), earnings_calendar.MAX_SYMBOLS):
            part = earnings_calendar.earnings(','.join(symbols[k:k + earnings_calendar.MAX_SYMBOLS]),
                                              days=CATALYST_DAYS, now=now, fetch=guarded)
            reports = reports or {'reports': {}, 'failed_dates': [], 'none_within_days': []}
            reports['reports'].update(part.get('reports') or {})
            reports['failed_dates'] = sorted(set(reports['failed_dates']) | set(part.get('failed_dates') or []))
            reports['none_within_days'] += part.get('none_within_days') or []
    except Exception as e:  # noqa: BLE001 - named in the prompt, never "no catalysts"
        error = type(e).__name__
    cal = intel.get('calendar') if isinstance(intel.get('calendar'), list) else None
    return upcoming_catalysts(reports, cal, now, held, error, intel.get('calendar_error'))


def triggers(inputs: dict) -> list[str]:
    """A scheduled brief always runs; it needs something to read."""
    return ['scheduled_brief'] if inputs.get('positions') or len(inputs.get('sources') or []) > 1 else []


def prompt(inputs: dict, fired: list[str]) -> str:
    # The sources go first: they were the digest's last key, so a full desk cut them off at DIGEST_MAX and the model had
    # nothing to cite (2026-11-03: "no point cites a known source").
    sources = news_line(inputs) + json.dumps(inputs.get('sources') or [], default=str, separators=(',', ':'))
    earnings = json.dumps(inputs.get('earnings') or [], default=str, separators=(',', ':'))
    head = ('sources', 'earnings', 'upcoming_catalysts', 'recall')
    text = json.dumps({k: v for k, v in inputs.items() if k not in head}, default=str, separators=(',', ':'))[:DIGEST_MAX]
    upcoming = ''
    if 'upcoming_catalysts' in inputs:   # its own line: a full desk never cuts it off at DIGEST_MAX
        upcoming = (f'Upcoming catalysts (next {CATALYST_DAYS} days: earnings of held names and big names in the news, the '
                    f'next {MACRO_N} macro releases, the next {IPO_N} IPOs of $1bn or more (kind "ipo": a listing day, '
                    f'not a time); "failed" dates or an error mean the calendar could not be read, so a '
                    f'name missing then is unknown, not clear):\n'
                    + json.dumps(inputs['upcoming_catalysts'], default=str, separators=(',', ':')) + '\n')
    return (f'Numbered sources (cite them by n, as integers in refs):\n{sources}\nLarge companies reporting around today '
            f'(status "reported" means the report is already out: never call it coming):\n{earnings}\n'
            f'{upcoming}Desk data at {inputs.get("at")} (JSON):\n{text}\n'
            + str(inputs.get('recall') or '') + TEMPLATE % json.dumps(list(SENTIMENTS)))


def _unmarked(text) -> str:
    """The text without citation marks: a point's refs carry them, and the page links them."""
    return re.sub(r'\s*\[\d+(?:\s*,\s*\d+)*\]', '', str(text or '')).strip()


def _ref(r) -> int | None:
    """A cited source's number: 3, 3.0, "3" or "[3]" (models vary), else None."""
    if isinstance(r, bool):
        return None
    m = re.fullmatch(r'\[?(\d+)(?:\.0)?\]?', str(r).strip())
    return int(m[1]) if m else None


_CLAIM_NUMBER_RE = re.compile(
    r'(?<![A-Za-z0-9_])(?:\$\s*\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:,\d{3})*\.\d+%?|\d+%)(?![A-Za-z0-9_])'
)
_INPUT_NUMBER_RE = re.compile(r'-?\d+(?:,\d{3})*(?:\.\d+)?')


def _allowed_numbers(sources: list[dict], inputs: dict | None = None) -> dict[int, set[float]]:
    """Numbers present in ``sources`` and ``inputs`` (plus ``x * 100`` and ``x / 100`` for ratio/percent conversions),
    keyed by decimal places 0..4 so formatted figures like ``+1.2%`` from ``0.012`` match without ``$2.05`` matching ``2``."""
    stripped = [{k: v for k, v in s.items() if k != 'n'} for s in sources if isinstance(s, dict)]
    blob = json.dumps([stripped, inputs or {}], default=str)
    out: dict[int, set[float]] = {nd: set() for nd in range(5)}
    for raw in _INPUT_NUMBER_RE.findall(blob):
        try:
            val = float(raw.replace(',', ''))
        except ValueError:
            continue
        for v in (val, abs(val), val * 100.0, abs(val) * 100.0, val / 100.0, abs(val) / 100.0):
            for nd in range(5):
                out[nd].add(round(v, nd))
    return out


def _ungrounded_numbers(text: str, allowed: dict[int, set[float]]) -> list[str]:
    """Quantitative claims (``$X``, ``X.Y``, ``X%``) in ``text`` that do not appear in ``allowed`` at their precision."""
    bad = []
    for m in _CLAIM_NUMBER_RE.finditer(text or ''):
        raw = m.group(0)
        num_str = raw.lstrip('$').rstrip('%').replace(',', '').strip()
        try:
            val = float(num_str)
        except ValueError:
            continue
        dec = min(len(num_str.split('.')[1]) if '.' in num_str else 0, 4)
        if round(val, dec) not in allowed[dec]:
            bad.append(raw)
    return bad


def check(answer: dict | None, sources: list[dict], inputs: dict | None = None) -> dict:
    """The model's brief, with only cited points kept, or ValueError naming what is wrong."""
    if not isinstance(answer, dict):
        raise ValueError('no JSON object in the answer')
    if answer.get('sentiment') not in SENTIMENTS:
        raise ValueError(f"sentiment {str(answer.get('sentiment'))[:40]!r} is not one of {SENTIMENTS}")
    if not isinstance(answer.get('headline'), str) or not answer['headline'].strip():
        raise ValueError('headline missing')
    known = {s['n'] for s in sources}
    allowed = _allowed_numbers(sources, inputs)
    points = []
    for p in answer.get('points') if isinstance(answer.get('points'), list) else []:
        refs = [n for n in map(_ref, p.get('refs') if isinstance(p, dict) and isinstance(p.get('refs'), list) else [])
                if n in known]
        if refs and str(p.get('title') or p.get('detail') or '').strip():
            title, detail = _unmarked(p.get('title'))[:300], _unmarked(p.get('detail'))[:300]
            bad = _ungrounded_numbers(f'{title} {detail}', allowed)
            if bad:
                raise ValueError(f'ungrounded number {bad[0]} not in given data')
            points.append({'title': title, 'detail': detail, 'refs': refs[:10]})
    if not points:
        raise ValueError('no point cites a known source')
    headline = _unmarked(answer['headline'])[:140]
    summary = _unmarked(answer.get('summary'))[:450]
    our_book = str(answer.get('our_book') or '')[:600]
    for text in (headline, summary, *( [our_book] if inputs is not None else [] )):
        bad = _ungrounded_numbers(text, allowed)
        if bad:
            raise ValueError(f'ungrounded number {bad[0]} not in given data')
    def rows(key: str, fields: tuple) -> list[dict]:
        items = answer.get(key) if isinstance(answer.get(key), list) else []
        out_rows = []
        for r in items:
            if not isinstance(r, dict):
                continue
            row = {f: str(r.get(f) or '')[:300] for f in fields}
            if inputs is not None and 'why' in row:
                bad_why = _ungrounded_numbers(row['why'], allowed)
                if bad_why:
                    raise ValueError(f'ungrounded number {bad_why[0]} not in given data')
            out_rows.append(row)
        return out_rows[:10]
    return {'headline': headline, 'sentiment': answer['sentiment'],
            'summary': summary, 'points': points[:5],
            'standouts': rows('standouts', ('symbol', 'why')), 'watch': rows('watch', ('what', 'when', 'why')), 'our_book': our_book,
            'lesson': str(answer.get('lesson') or '').strip()[:300]}


def body(brief: dict, inputs: dict, model: str, now: datetime) -> dict:
    """The inbox body: the brief, its sources, provenance and a receipt built from the inputs."""
    held = sorted({str(p['symbol']).upper() for p in inputs.get('positions') or []})[:30]
    ids = [f'position:{s}' for s in held]
    day = now.date().isoformat()
    lesson = brief.pop('lesson', '') or 'No lesson drawn: the brief read the desk snapshot only.'
    receipt = {'evidence_ids': ids, 'window': {'from': day, 'to': day},
               'sample': {'n': len(held), 'basis': f'held positions in /api/desk at {inputs.get("at")}'[:120]},
               'lesson': lesson[:400],
               'next': {'kind': 'no_change' if ids else 'unavailable',
                        'detail': 'In-service brief (ops/jobs/desk_brief.py): no ideas or reviews posted.'
                        if ids else 'No held position to cite; in-service brief only.'}}
    return {**brief, 'sources': [{'n': s['n'], 'headline': s['headline'], 'url': s.get('url'), 'at': s.get('at'),
                                  'source': str(s['source'])[:80] if s.get('source') else None}
                                 for s in inputs.get('sources') or []],
            'model': model, 'prompt_version': PROMPT_VERSION, 'receipt': receipt}


def store(doc_body: dict) -> str:
    """``POST /api/inbox?kind=brief``'s path in-process (terminal/service.py ``inbox_write``): validate, receipt rule,
    save, one activity row."""
    from lab.trading import live
    from lab.analyst import documents as analyst
    from lab.core import activity
    doc = analyst.validate('brief', doc_body, exists=analyst.evidence_exists(live.STATE_DIR))
    warnings = analyst.require_receipt('brief', doc)
    analyst.save('brief', doc)
    activity.log('learning', analyst.describe('brief', doc), source='desk brief job')
    return f"stored brief at {doc['at']} ({len(doc['points'])} point(s))" + (f'; {warnings}' if warnings else '')


def run(now: datetime | None = None, db: Path | None = None, inputs: dict | None = None, apply: bool = True,
        cfg: common.LLMConfig | None = None, llm: common.OneCall | None = None, saver=store) -> common.Result:
    now = now or datetime.now(timezone.utc)
    cfg = cfg or common.LLMConfig.from_env(job=JOB)
    cfg = dataclasses.replace(cfg, max_tokens=min(max(cfg.max_tokens, MAX_TOKENS), common.HARD_MAX_TOKENS))
    try:
        inputs = inputs if inputs is not None else load(now=now)
    except Exception as e:
        return common.log_event(JOB, 'load_error', e, db, now)
    lessons, recall_error = recall.read(db, recall.lessons)
    inputs = {**inputs, 'recall': recall.block(lessons, RECALL_TITLE)}
    res = common.run_job(JOB, inputs, triggers, prompt, SYSTEM, db=db, cfg=cfg, llm=llm, now=now,
                         response_format=BRIEF_SCHEMA)
    if res.status != 'llm':
        return res
    res.output = f'{res.output}\n-> {recall.note(lessons, recall_error)}'
    try:
        brief = check(common.extract_json(res.output), inputs.get('sources') or [], inputs)
    except ValueError as e:
        common.log_event(JOB, 'rejected', f'answer refused: {e}', db, now)
        res.output = f'{res.output}\n-> answer refused: {e}'
        return res
    doc = body(brief, inputs, model_of(db, now) or cfg.model, now)
    if not apply:
        res.output = f'{res.output}\n(dry run; with --apply would store the brief)'
        return res
    try:
        note = saver(doc)
    except Exception as e:   # the inbox's validation refused it: logged, the previous brief stays
        note = f'store refused: {type(e).__name__}: {e}'[:500]
    common.log_event(JOB, 'acted', f'{note}; {recall.note(lessons, recall_error)}', db, now)
    res.output = f'{res.output}\n-> {note}'
    return res


def model_of(db: Path | None, now: datetime, job: str = JOB) -> str | None:
    """The backend:model that answered ``job``'s run at ``now`` (``job_runs.model`` of its ``llm`` row)."""
    con = common.connect(db)
    try:
        row = con.execute("SELECT model FROM job_runs WHERE job = ? AND status = 'llm' AND started_at = ? "
                          'ORDER BY id DESC LIMIT 1', (job, now.isoformat(timespec='seconds'))).fetchone()
    finally:
        con.close()
    return row[0] if row else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--input', help='a saved digest instead of the live desk')
    ap.add_argument('--apply', action='store_true', help='store the brief (the inbox path)')
    a = ap.parse_args(argv)
    inputs = json.load(open(a.input, encoding='utf-8')) if a.input else None
    return common.report(JOB, run(inputs=inputs, apply=a.apply))


if __name__ == '__main__':
    sys.exit(main())

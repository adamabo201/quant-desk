"""Forecaster job (docs/routines/forecaster.md): the forecast lifecycle, deterministic first.

Inputs: the copy the bot serves (``lab.predmarkets.forecast_feed.current_copy``, what ``/api/forecasts`` answers) and, per active
forecast, Kalshi's public market (mid, result, close time). In pure Python, before any model:
1. **Settle**: a market that reports ``yes``/``no`` settles its forecast with the outcome and Brier scores (AI and
   market at forecast), the formulas of ``lab.predmarkets.forecast_review``. No call needed for that.
   A retired forecast with a ``history`` is read until its market settles and gets the outcome (``tracked``); every
   active forecast without a history is seeded with its current pair (``start_history``). Every set, move and retire
   appends ``{at, action, p, mid}`` to ``history`` (``log_pair``), the record E8 scores (#2801).
2. **Track record**: settled count, mean Brier, beat-market count (``forecast_review.track_record``), into the report.
3. **Triggers** (the gate for the one call): ``review_due:<id>`` (``review_by`` reached), ``outside_band:<id>`` (mid
   outside ``[low, high]``), ``moved:<id>`` (mid moved more than ``MOVE`` since the forecast), ``closing:<id>``
   (closes within ``CLOSING``), ``few_active:<n>`` (fewer than ``MIN_ACTIVE``: seed new events).
Nothing fired and nothing settled -> a 0-token row and a "no changes" review posted (the copy's review time is
what keeps the "Forecast routine" source fresh). Only settlements -> ``checked`` (0 tokens). Otherwise one capped
call answers JSON ``{"summary", "changes": [{id, action: keep|move|retire, probability, low, high, reason}],
"new_events": [{market, question, probability, low, high, review_by, thesis, sources}]}``. ``apply_changes`` keeps only what
passes its guards (an active id; ``0.01 <= low <= p <= high <= 0.99``; a move only against a live Kalshi mid, ending within
``MAX_MOVE`` of it, and a step of at most ``MAX_MOVE`` unless the forecast already sat more than ``MAX_MOVE`` from the mid, so
three runs a day cannot walk a forecast away from the market (#2849: with no mid, steps of 0.15 or less walked
fed-dec-2026-hike25 from 0.79 to 0.25 in eight runs)); a refused move is a change line with its reason. A keep or a move
sets ``review_by`` after today (the answer's, at most ``REVIEW_MAX`` out, else ``REVIEW_EVERY``, not past the market's
close), and a move leads the thesis with its own line; an active forecast left with ``review_by`` passed or a thesis
whose first ``a -> b`` names a ``b`` more than ``MAX_MOVE`` from its probability is stored with ``review_flags`` and a
"flagged" change line, never as a clean forecast; a new event
must come from this run's universe shortlist (``lab.predmarkets.universe``: every open Kalshi event in every category,
screened and diversified, scanned only when ``few_active`` fires; ``FORECAST_UNIVERSE=0`` skips the scan and so seeds
nothing), be an open Kalshi market with a spread of at most ``MAX_SPREAD`` and a band within ``MAX_MOVE`` of its
mid, sit on an event no active forecast holds and in a category with fewer than ``MAX_PER_CATEGORY`` active; at
most ``MAX_NEW`` are added per run up to ``MAX_ACTIVE``. With ``--apply`` (or in the scheduler) the copy goes
through ``forecast_feed.post``: the same validation and table (``forecast_posts``) as ``POST /api/inbox?kind=forecasts``;
the bot applies it at its next scanner cycle.

CLI: ``python -m ops.jobs.forecaster [--input copy.json] [--no-market] [--apply]``.
"""
from __future__ import annotations

import argparse
import copy as _copy
import dataclasses
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.analyst import recall
from ops.jobs import common

JOB = 'forecaster'
# Owner, 2026-11-14: "I want to be a broad market scanner". MAX_ACTIVE is forecast_review.MAX_ACTIVE, the bound
# every posted copy is checked against; seeding fires below MIN_ACTIVE, so the book refills as forecasts settle.
MIN_ACTIVE, MAX_ACTIVE, MAX_NEW = 30, 40, 6
MAX_PER_CATEGORY = 8        # active forecasts per Kalshi category (Sports, Politics, Economics, ...)
MAX_MOVE = 0.15
HISTORY_MAX = 40            # (p, mid) pairs kept per forecast (log_pair); three runs a day cannot reach it before close
MOVE = 0.08                # lab.predmarkets.forecast_review.MOVE: the market moved this much since the forecast
MAX_SPREAD = 0.04           # docs/routines/forecaster.md: spread <= 4c for a new event
CLOSING = timedelta(hours=24)
REVIEW_EVERY = timedelta(days=7)   # a keep or move with no usable review_by in the answer is due again in a week
REVIEW_MAX = timedelta(days=30)    # the latest review_by an answer may set
ARROW = re.compile(r'(\d?\.\d+)\s*(?:->|→)\s*(\d?\.\d+)')   # "0.74 -> 0.79": the move a thesis says it made
MAX_TOKENS = 4096            # common.HARD_MAX_TOKENS: changes plus six new events; Gemini counts its thinking here too
KALSHI = 'https://api.elections.kalshi.com/trade-api/v2/markets/'
TICKER = re.compile(r'KX[A-Z0-9.\-]{3,60}')
AUTHOR = 'ops.jobs.forecaster (one-call review)'
SYSTEM = ('You are the forecasting analyst of a paper/demo trading desk (lab/forecasts/PLAYBOOK.md). Anchor to outside-view '
          'base rates first, adjust for specific catalysts second, and be calibrated: a band that contains the '
          'market is a good outcome; being busy is not. Answer with one JSON object only.')


def active(forecasts: list[dict]) -> list[dict]:
    return [f for f in forecasts if f.get('status', 'active') == 'active']


def tracked(forecasts: list[dict]) -> list[dict]:
    """The forecasts whose market is read each run: the active ones, and a retired one with a ``history`` until its
    market settles, so E8 scores its pairs at the outcome (#2801)."""
    return active(forecasts) + [f for f in forecasts if f.get('status') == 'retired' and f.get('history')
                                and f.get('outcome') is None]


def log_pair(f: dict, now: datetime, action: str, mid: float | None) -> None:
    """Append ``{at, action, p, mid}`` to ``f['history']``: every seed, set, move and retire with the probability and
    the live Kalshi mid at that moment (E8, lab/research/studies/ai_calibration_preregistration.md). Append-only; past
    ``HISTORY_MAX`` entries later ones are dropped, never chosen."""
    h = f.get('history') if isinstance(f.get('history'), list) else []
    if len(h) < HISTORY_MAX:
        h.append({'at': common.iso_z(now), 'action': action, 'p': f.get('probability'),
                  'mid': round(mid, 3) if isinstance(mid, (int, float)) else None})
    f['history'] = h


def start_history(forecasts: list[dict], now: datetime) -> list[str]:
    """Give every active forecast with a live mid and no ``history`` its current pair as a ``seed`` entry, once."""
    n = 0
    for f in active(forecasts):
        if not f.get('history') and f.get('_mid') is not None:
            log_pair(f, now, 'seed', f['_mid'])
            n += 1
    return [f'history started for {n} forecast(s) (E8, #2801)'] if n else []


def settle(forecasts: list[dict], now: datetime) -> list[str]:
    """Settle, in place, every active forecast whose market reported a result, and record the outcome on a tracked
    retired one (it stays retired, with no Brier of its own); returns the change lines."""
    lines = []
    for f in tracked(forecasts):
        if f.get('status') == 'retired' and f.get('_result') in ('yes', 'no'):
            f.update(outcome=1.0 if f['_result'] == 'yes' else 0.0, settled_at=now.isoformat(timespec='seconds'))
            lines.append(f"{f['id']}: retired, market settled {f['_result']} (scored by E8 from its history)")
    for f in active(forecasts):
        if f.get('_result') not in ('yes', 'no'):
            continue
        y = 1.0 if f['_result'] == 'yes' else 0.0
        m = f.get('market_at_forecast')
        f.update(status='settled', outcome=y, brier_ai=round((f['probability'] - y) ** 2, 4),
                 brier_market=round((m - y) ** 2, 4) if isinstance(m, (int, float)) else None,
                 settled_at=now.isoformat(timespec='seconds'))
        lines.append(f"{f['id']}: settled {f['_result']} (Brier AI {f['brier_ai']}, market {f['brier_market']})")
    return lines


def track_record(forecasts: list[dict]) -> dict:
    from lab.predmarkets.forecast_review import track_record as tr
    return tr([f for f in forecasts if f.get('status') == 'settled'])


def triggers(inputs: dict) -> list[str]:
    today = inputs.get('today') or date.today().isoformat()
    now = inputs.get('now') or datetime.now(timezone.utc)
    live = active(inputs.get('forecasts', []))
    fired = []
    for f in live:
        mid = f.get('_mid')
        if f.get('review_by') and str(f['review_by'])[:10] <= today:
            fired.append(f"review_due:{f['id']}")
        if mid is not None and f.get('low') is not None and f.get('high') is not None \
                and not (f['low'] <= mid <= f['high']):
            fired.append(f"outside_band:{f['id']}")
        elif mid is not None and isinstance(f.get('market_at_forecast'), (int, float)) \
                and abs(mid - f['market_at_forecast']) > MOVE:
            fired.append(f"moved:{f['id']}")
        if f.get('_close') and now <= f['_close'] <= now + CLOSING:
            fired.append(f"closing:{f['id']}")
    if len(live) < MIN_ACTIVE:
        fired.append(f'few_active:{len(live)}')
    return fired


def category_of(f: dict) -> str:
    return f.get('category') or 'Other'


def event_of(f: dict) -> str:
    """The Kalshi event a forecast sits on (strikes of one event are one bet, as ``kalshi_trader.exposure`` counts)."""
    return f.get('event') or str(f.get('market') or '').rsplit('-', 1)[0]


def _shortlist_text(inputs: dict) -> str:
    u = inputs.get('universe') or {}
    rows = u.get('shortlist') or []
    if not rows:
        return '\nNo universe shortlist this run (' + str(u.get('error') or u.get('off') or 'not scanned') + '): new_events [].'
    held = Counter(category_of(f) for f in active(inputs.get('forecasts', [])))
    cols = ('market', 'category', 'title', 'outcome', 'mid', 'spread', 'close', 'volume_24h')
    return (f"\nUniverse shortlist ({u['events']} open Kalshi events in {len(u['categories'])} categories, {u['passed']} passed "
            f"the screen: {u['screen']}; as_of {u['as_of']}). Active per category: {json.dumps(dict(held))}. Columns "
            f'{list(cols)}:\n' + '\n'.join(json.dumps([r[k] for k in cols], ensure_ascii=False) for r in rows))


RECALL_TITLE = 'Settled forecasts like the active ones (same series, then category) and how each scored'  # #2763


def prompt(inputs: dict, fired: list[str]) -> str:
    rows = [{k: f.get(k) for k in ('id', 'market', 'question', 'probability', 'low', 'high', 'review_by', '_mid')}
            for f in active(inputs.get('forecasts', []))]
    seed = any(x.startswith('few_active:') for x in fired)
    return ('Today: ' + str(inputs.get('today') or date.today().isoformat()) + '\nTriggers: ' + ', '.join(fired) + '\nTrack record: ' + json.dumps(inputs.get('track_record'))
            + '\nActive forecasts (_mid = live Kalshi mid):\n' + json.dumps(rows, indent=1)
            + (_shortlist_text(inputs) if seed else '')
            + str(inputs.get('recall') or '')
            + '\nAnswer one JSON object: {"summary": "<=300 chars", "changes": [{"id": "...", "action": '
            '"keep|move|retire", "probability": 0.x, "low": 0.x, "high": 0.x, "review_by": "YYYY-MM-DD", '
            '"reason": "<=200 chars"}], '
            '"new_events": [{"market": "KX... Kalshi ticker", "question": "...", "probability": 0.x, "low": 0.x, '
            '"high": 0.x, "review_by": "YYYY-MM-DD", "thesis": "<=300 chars", "sources": ["https://..."]}]}. '
            f'One change per triggered id; a move needs a _mid and ends within {MAX_MOVE} of it, at most {MAX_MOVE} from '
            f'probability unless probability is already more than {MAX_MOVE} from _mid; low <= probability <= high; '
            'review_by after today (default a week). new_events only if '
            f'few_active fired, at most {MAX_NEW}, each a market from the shortlist: any category (sports, politics, '
            f'weather, entertainment, tech, crypto, economics, ...), one per event, at most {MAX_PER_CATEGORY} active per '
            'category, spread over categories; pick only where a base rate or a dated source anchors you, and say it.')


def _band_ok(p: float, lo: float, hi: float) -> bool:
    return 0.01 <= lo <= p <= hi <= 0.99


def move_refused(p: float, lo: float, hi: float, old: float, mid: float | None) -> str | None:
    """Why a move to ``p`` (band ``lo``-``hi``) from ``old`` is refused, or None. A move needs the live mid: with none,
    steps of ``MAX_MOVE`` each ratchet a forecast anywhere (#2849). Toward a mid more than ``MAX_MOVE`` away it may
    jump to within ``MAX_MOVE`` of it; a forecast that far off could otherwise never be corrected."""
    eps = 1e-9
    if not _band_ok(p, lo, hi):
        return f'band {lo}-{hi} must hold it within 0.01-0.99'
    if mid is None:
        return 'no live Kalshi mid to anchor it'
    if abs(p - mid) > MAX_MOVE + eps:
        return f'{abs(p - mid):.3f} from the Kalshi mid {round(mid, 3)}; at most {MAX_MOVE}'
    if abs(p - old) > MAX_MOVE + eps and abs(old - mid) <= MAX_MOVE + eps:
        return f'a {abs(p - old):.3f} step from {old}; at most {MAX_MOVE}'
    return None


def next_review(change: dict, f: dict, now: datetime) -> str:
    """The ``review_by`` a keep or move sets: the answer's date when it is after today and at most ``REVIEW_MAX`` out,
    else ``REVIEW_EVERY`` from today; never past the market's close when that is after today."""
    today = now.date()
    try:
        want = date.fromisoformat(str(change.get('review_by'))[:10])
    except ValueError:
        want = None
    if want is None or not today < want <= today + REVIEW_MAX:
        want = today + REVIEW_EVERY
    close = f.get('_close')
    if close and today < close.date() < want:
        want = close.date()
    return want.isoformat()


def review_flags(f: dict, today: date) -> list[str]:
    """What makes an active forecast unclean, checked without a model: a ``review_by`` that has passed, or a thesis
    whose first ``a -> b`` (the move it says it made) names a ``b`` more than ``MAX_MOVE`` from the stored probability."""
    flags = []
    rb = str(f.get('review_by') or '')[:10]
    if rb <= today.isoformat():
        flags.append(f'review_by {rb or "missing"} has passed')
    said = ARROW.search(str(f.get('thesis') or ''))
    if said and abs(float(said.group(2)) - float(f['probability'])) > MAX_MOVE + 1e-9:
        flags.append(f'thesis says {said.group(2)}, stored {f["probability"]}')
    return flags


def apply_changes(forecasts: list[dict], answer: dict, now: datetime, model: str | None,
          market_fn=None, universe: dict | None = None) -> tuple[list[dict], list[str]]:
    """``(new forecasts, change lines)``: the answer's changes and new events that pass the guards, on a copy. A new
    event must be on ``universe``'s shortlist; without a shortlist none is added."""
    out = _copy.deepcopy(forecasts)
    by_id = {f.get('id'): f for f in active(out)}
    stamp = {'updated_at': common.iso_z(now), 'author': AUTHOR, 'model': model, 'prompt_version': prompt_version()}
    lines = []
    for c in answer.get('changes') or []:
        f = by_id.get(c.get('id')) if isinstance(c, dict) else None
        if f is None:
            continue
        action, reason = c.get('action'), str(c.get('reason') or '')[:200]
        if action == 'retire':
            log_pair(f, now, 'retire', f.get('_mid'))
            f['status'] = 'retired'
            lines.append(f"{f['id']}: retired ({reason})")
        elif action == 'keep':
            f['review_by'] = next_review(c, f, now)
            lines.append(f"{f['id']}: kept at {f['probability']}; next review {f['review_by']}")
            continue
        elif action == 'move':
            try:
                p, lo, hi = (float(c.get(k, f.get(k))) for k in ('probability', 'low', 'high'))
            except (TypeError, ValueError):
                continue
            why = move_refused(p, lo, hi, float(f['probability']), f.get('_mid'))
            if why:
                lines.append(f"{f['id']}: move to {round(p, 3)} refused ({why})")
                continue
            old, mid = f['probability'], round(f['_mid'], 3)
            f.update(probability=round(p, 3), low=round(lo, 3), high=round(hi, 3), review_by=next_review(c, f, now),
                     thesis=(f"{now.date().isoformat()}: {old} -> {round(p, 3)} (Kalshi mid {mid}): {reason}. "
                             f"{f.get('thesis') or ''}")[:600].rstrip())
            log_pair(f, now, 'move', f['_mid'])
            lines.append(f"{f['id']}: {old} -> {f['probability']} (band {f['low']}-{f['high']}; {reason})")
        else:
            continue
        f.update(stamp)
        if f.get('_mid') is not None:
            f['market_at_forecast'] = round(f['_mid'], 3)
    known = {f.get('market') for f in out} | {f.get('id') for f in out}
    offered = {r['market']: r for r in (universe or {}).get('shortlist') or []}
    held_events = {event_of(f) for f in active(out)}
    per_cat = Counter(category_of(f) for f in active(out))
    added = 0
    for e in answer.get('new_events') or []:
        if added >= MAX_NEW or len(active(out)) >= MAX_ACTIVE or not isinstance(e, dict):
            break
        ticker = str(e.get('market') or '')
        row = offered.get(ticker)
        if not TICKER.fullmatch(ticker) or ticker in known or row is None or row['event'] in held_events \
                or per_cat[row['category']] >= MAX_PER_CATEGORY:
            continue
        try:
            p, lo, hi = (float(e[k]) for k in ('probability', 'low', 'high'))
            review_by = date.fromisoformat(str(e['review_by'])[:10]).isoformat()
        except (KeyError, TypeError, ValueError):
            continue
        if review_by <= now.date().isoformat():   # born due: it would ask for a review every run
            continue
        m = (market_fn or market_full)(ticker)
        if not m or m.get('status') not in ('open', 'active') or m.get('spread') is None or m['spread'] > MAX_SPREAD \
                or not _band_ok(p, lo, hi) or abs(p - m['mid']) > MAX_MOVE:
            continue
        sources = [{'title': 'Kalshi market', 'url': f'https://kalshi.com/markets/{ticker.lower()}'}]
        sources += [{'title': 'source', 'url': s} for s in e.get('sources') or []
                    if isinstance(s, str) and s.startswith('https://')][:4]
        fid = re.sub(r'[^a-z0-9]+', '-', ticker.lower()).strip('-')[:60]
        out.append({'id': fid, 'market': ticker, 'question': str(e.get('question') or ticker)[:200],
                    'probability': round(p, 3), 'low': round(lo, 3), 'high': round(hi, 3),
                    'thesis': str(e.get('thesis') or '')[:600], 'keywords': [], 'sources': sources,
                    'review_by': review_by, 'status': 'active', 'market_at_forecast': round(m['mid'], 3),
                    'category': row['category'], 'event': row['event'], **stamp})
        log_pair(out[-1], now, 'set', m['mid'])
        known |= {ticker, fid}
        held_events.add(row['event'])
        per_cat[row['category']] += 1
        added += 1
        lines.append(f'{fid}: new at {round(p, 3)} (band {round(lo, 3)}-{round(hi, 3)}; Kalshi mid {round(m["mid"], 3)}; '
                     f'{row["category"]})')
    for f in active(out):
        flags = review_flags(f, now.date())
        if flags:
            f['review_flags'] = flags
            lines.append(f"{f['id']}: flagged ({'; '.join(flags)})")
        else:
            f.pop('review_flags', None)
    for f in out:
        for k in ('_mid', '_result', '_close'):
            f.pop(k, None)
    return out, lines


def prompt_version() -> str:
    try:
        return subprocess.run(['git', 'log', '-1', '--format=%h', '--', 'ops/jobs/forecaster.py'], cwd=common.ROOT,
                              capture_output=True, text=True, timeout=5).stdout.strip() or 'ops.jobs.forecaster'
    except Exception:
        return 'ops.jobs.forecaster'


def _dollars(x) -> float | None:
    try:
        return None if x in (None, '') else float(x)
    except (TypeError, ValueError):
        return None


def market_full(ticker: str) -> dict | None:
    """``{mid, spread, result, status, close}`` of a Kalshi market (prices 0..1), or None when unavailable."""
    try:
        m = common.get_json(KALSHI + ticker, token_env='').get('market', {})
    except Exception:
        return None
    # Kalshi quotes in dollars (``yes_bid_dollars``, a string); the integer-cent ``yes_bid`` is gone from its payloads, and
    # reading only it left every mid and spread None, so no new event could pass the spread guard.
    bid, ask = _dollars(m.get('yes_bid_dollars')), _dollars(m.get('yes_ask_dollars'))
    ok = bid is not None and ask is not None and ask > 0
    close = None
    try:
        close = datetime.fromisoformat(str(m.get('close_time')).replace('Z', '+00:00')) if m.get('close_time') else None
    except ValueError:
        pass
    return {'mid': (bid + ask) / 2 if ok else None, 'spread': round(ask - bid, 4) if ok else None,
            'result': m.get('result') or None, 'status': m.get('status'), 'close': close}


def load(path: str | None = None, with_market: bool = True) -> dict:
    if path:
        doc = json.load(open(path, encoding='utf-8'))
    else:
        from lab.predmarkets import forecast_feed
        doc = forecast_feed.current_copy()
    forecasts = doc.get('forecasts', doc) if isinstance(doc, dict) else doc
    forecasts = json.loads(forecasts) if isinstance(forecasts, str) else forecasts
    report = doc.get('last_review') if isinstance(doc, dict) else None
    report = json.loads(report) if isinstance(report, str) else (report or {})
    if with_market:
        for f in tracked(forecasts):
            m = market_full(f['market']) if f.get('market') else None
            if m:
                f['_mid'], f['_result'], f['_close'] = m['mid'], m['result'], m['close']
    return {'forecasts': forecasts, 'last_review': report}


def scan_universe(forecasts: list[dict], now: datetime, scan_fn=None) -> dict:
    """This run's universe (``lab.predmarkets.universe.scan``), or ``{off}``/``{error}`` with the reason: never empty."""
    if os.environ.get('FORECAST_UNIVERSE') == '0':
        return {'off': 'FORECAST_UNIVERSE=0'}
    from lab.predmarkets import universe
    try:
        return (scan_fn or universe.scan)(now, exclude_events={event_of(f) for f in active(forecasts)})
    except Exception as e:  # the report says why no new event was offered; the run's other work goes on
        return {'error': f'Kalshi universe scan failed: {type(e).__name__}: {e}'[:300]}


def post(forecasts: list[dict], report: dict, lines: list[str], fired: list[str], summary: str, now: datetime,
         model: str | None, universe: dict | None = None) -> str:
    from lab.predmarkets import forecast_feed
    from lab.predmarkets import universe as uni
    tr = track_record(forecasts)
    notes = [f"Track record: {tr['settled']} settled, mean Brier AI {tr['mean_brier_ai']}, beat market "
             f"{tr['ai_beats_market']}."]
    scanned = {}
    if universe is not None:   # a run that scanned shows this scan; one that did not keeps the last one, with its as_of
        notes.append(uni.summary_line(universe))
        scanned = {'universe': {k: v for k, v in universe.items() if k != 'shortlist'}}
    doc = forecast_feed.post({'forecasts': forecasts, 'last_review': {
        **(report or {}), **scanned, 'at': common.iso_z(now), 'trigger': 'scheduled job: ' + (', '.join(fired) or 'settlement'),
        'summary': summary[:300] or '; '.join(lines)[:300] or 'No changes: no forecast needed a review.', 'changes': lines, 'notes': notes, 'model': model,
        'prompt_version': prompt_version()}}, now=now)
    return f"posted forecasts copy {doc.get('id')} ({len(lines)} change(s))"


def run(now: datetime | None = None, db: Path | None = None, inputs: dict | None = None, apply: bool = True,
        cfg: common.LLMConfig | None = None, llm: common.OneCall | None = None, market_fn=None,
        universe_fn=None) -> common.Result:
    now = now or datetime.now(timezone.utc)
    cfg = cfg or common.LLMConfig.from_env(job=JOB)
    try:
        inputs = inputs if inputs is not None else load()
    except Exception as e:
        return common.log_event(JOB, 'load_error', e, db, now)
    inputs = {**inputs, 'forecasts': _copy.deepcopy(inputs['forecasts']), 'now': now,
              'today': now.date().isoformat()}
    settled = settle(inputs['forecasts'], now) + start_history(inputs['forecasts'], now)
    inputs['track_record'] = track_record(inputs['forecasts'])
    if 'universe' not in inputs and len(active(inputs['forecasts'])) < MIN_ACTIVE:   # few_active will fire: seed
        inputs['universe'] = scan_universe(inputs['forecasts'], now, universe_fn)
    live = active(inputs['forecasts'])
    found, recall_error = recall.read(db, lambda con: recall.cases(con, JOB, [f.get('market') for f in live],
                                                                   [f.get('category') for f in live]))
    inputs['recall'] = recall.block(found, RECALL_TITLE)
    cfg = dataclasses.replace(cfg, max_tokens=min(max(cfg.max_tokens, MAX_TOKENS), common.HARD_MAX_TOKENS))
    res = common.run_job(JOB, inputs, triggers, prompt, SYSTEM, db=db, cfg=cfg, llm=llm, now=now)
    if res.status == 'idle' and settled:
        res = common.log_event(JOB, 'checked', 'settled: ' + '; '.join(settled), db, now)
    answer = common.extract_json(res.output) if res.status == 'llm' else None
    if res.status == 'llm' and answer is None:   # malformed: nothing applied, logged beside the run
        common.log_event(JOB, 'rejected', 'answer refused: no JSON object', db, now)
    forecasts, lines = apply_answer(inputs['forecasts'], answer, now, cfg.model, market_fn, inputs.get('universe'))
    lines = settled + lines
    # A review that ran is posted even with no change (the routine's "no changes" report, docs/routines/forecaster.md
    # Budget): nothing fired (idle) or a well-formed answer. A refused, skipped or malformed call posts nothing new, so
    # the "Forecast routine" source row goes stale honestly.
    reviewed = res.status == 'idle' or answer is not None
    if apply and (lines or reviewed):
        try:
            note = post(forecasts, inputs.get('last_review'), lines, res.fired, str((answer or {}).get('summary') or ''),
                        now, cfg.model, inputs.get('universe'))
        except Exception as e:  # forecast_feed.post refused the copy (the inbox's 400): logged, the serving copy stays
            note = f'post refused: {type(e).__name__}: {e}'[:500]
        note = f'{note}; {recall.note(found, recall_error)}'
        common.log_event(JOB, 'acted', note, db, now)
        res.output = f'{res.output or ""}\n-> {note}'.strip()
    elif lines:
        res.output = f'{res.output or ""}\n(dry run; with --apply would post)\n' + '\n'.join(lines)
    return res


def apply_answer(forecasts, answer, now, model, market_fn, universe=None):
    if not answer:
        out = _copy.deepcopy(forecasts)
        for f in out:
            for k in ('_mid', '_result', '_close'):
                f.pop(k, None)
        return out, []
    return apply_changes(forecasts, answer, now, model, market_fn, universe)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--input', help='a saved /api/forecasts copy instead of the live copy')
    ap.add_argument('--no-market', action='store_true', help='skip the Kalshi market reads and the universe scan')
    ap.add_argument('--apply', action='store_true', help='post the copy through forecast_feed.post')
    a = ap.parse_args(argv)
    inputs = load(a.input, not a.no_market)
    if a.no_market:
        inputs['universe'] = {'off': '--no-market'}
    return common.report(JOB, run(inputs=inputs, apply=a.apply))


if __name__ == '__main__':
    sys.exit(main())

"""The desk analyst's position calls on rule-sleeve holdings, scored after the fact (owner, 2026-10-23: "improve our
decisions making"). Measurement only: it reads the analyst's stored posts and the trader's run reports, never the
journal's live state, an order or a size.

The analyst reviews every open position (``keep`` / ``watch`` / ``exit``). On an AI idea an ``exit`` closes it, so
the AI sleeve's own record scores that. On a position a rule sleeve holds, the bot never follows a review: until now
nothing said whether those warnings were right. Here each such call is marked against what the held side did next:

* the held side is the net sign of the rule sleeves' targets in the trader's latest run reports before the post
  (``journal['runs']``); a symbol no rule sleeve targeted is skipped;
* the outcome is the held side's gross return from the first daily close after the post to ``HORIZON`` closes later
  (a move before that close, which the analyst may already have seen, is never credited to it);
* ``flagged`` pools ``watch`` and ``exit``. A flag was right when the held side then lost; ``keep`` is the baseline.

Inference is the veto record's (``lab.analyst.vetoes.clustered``: date-clustered, overlap-aware, per calendar), so repeated
calls on the same session count once. Hypothetical, gross of costs, never P&L."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from lab.core import fsio
from lab.analyst import vetoes as vt

FILE = 'review_calls.json'
HISTORY = Path('analyst') / 'history.jsonl'
HORIZON = vt.HORIZON_SESSIONS
VERDICTS = ('keep', 'watch', 'exit')
FLAGGED = ('watch', 'exit')
RECENT = 8
ROWS = 'rows'  # every call, kept in FILE for the study export (#2260); ``read`` leaves them out
BASIS = 'hypothetical, gross of costs: the held side from the first close after the call to 5 closes later'


def norm(symbol) -> str:
    return str(symbol or '').replace('/', '').upper()


def bars_symbol(symbol: str) -> str:
    """The ``lab.data.loaders.bars`` name of a review's symbol (BTCUSD is bars' BTC/USD)."""
    from lab.data.loaders import CRYPTO
    return {k.replace('/', ''): k for k in CRYPTO}.get(norm(symbol), norm(symbol))


def _sign(sleeve: dict) -> dict[str, float]:
    sized = sleeve.get('shares') or sleeve.get('notional') or sleeve.get('weights') or {}
    return {norm(k): vt._num(v) or 0.0 for k, v in sized.items()} if isinstance(sized, dict) else {}


def held_at(runs: list[dict], at: str) -> dict[str, str]:
    """``{symbol: 'long'|'short'}`` the rule sleeves held at ``at``: each sleeve's targets in its latest executed run
    report before ``at`` (a skipped sleeve keeps its earlier targets), netted per symbol."""
    latest: dict[str, dict] = {}
    for r in sorted((r for r in runs or [] if isinstance(r, dict) and r.get('executed') and str(r.get('at') or '') < at),
                    key=lambda r: str(r['at'])):
        for name, s in (r.get('sleeves') or {}).items():
            if isinstance(s, dict) and not s.get('skipped'):
                latest[name] = _sign(s)
    net: dict[str, float] = {}
    for targets in latest.values():
        for sym, v in targets.items():
            net[sym] = net.get(sym, 0.0) + v
    return {sym: 'long' if v > 0 else 'short' for sym, v in net.items() if v}


def calls(posts: list[dict], runs: list[dict]) -> list[dict]:
    """Every Alpaca keep / watch / exit review of a rule-sleeve holding, oldest first. A review aimed at an AI idea
    (``sleeve`` or ``idea_id``) is left to the AI sleeve's own record."""
    out = []
    for doc in sorted((d for d in posts if d.get('kind') == 'reviews' and vt._stamp(d.get('at'))), key=lambda d: d['at']):
        held = held_at(runs, doc['at'])
        for r in doc.get('items') or []:
            if (not isinstance(r, dict) or r.get('venue') != 'alpaca' or r.get('verdict') not in VERDICTS
                    or r.get('sleeve') or r.get('idea_id')):
                continue
            side = held.get(norm(r.get('symbol')))
            if side:
                out.append({'at': doc['at'], 'symbol': norm(r['symbol']), 'verdict': r['verdict'], 'held': side,
                            'model': doc.get('model') or vt.UNRECORDED, 'why': str(r.get('why') or '')[:200]})
    return out


def score(call: dict, closes, now: datetime) -> dict | None:
    """The held side's gross return (percent) over ``HORIZON`` completed closes after the first close past the
    call, or None while pending. ``closes``: [(bar date, close)] in date order (``lab.data.loaders.bars``)."""
    sym = bars_symbol(call['symbol'])
    cal = vt.calendar_of({'symbol': sym})
    t = vt._when(call['at'])
    done = []
    for day, value in closes:
        end = vt.bar_close_time(cal, day)
        if end is not None and t < end <= now and vt._num(value):
            done.append(float(value))
            if len(done) > HORIZON:
                break
    if len(done) <= HORIZON:
        return None
    ret = (1 if call['held'] == 'long' else -1) * (done[HORIZON] / done[0] - 1) * 100
    return {'return_pct': round(ret, 3), 'held_lost': ret < 0,
            'session': vt.effective_session({'symbol': sym, 'reference': {'as_of': call['at']}})}


def stats(rows: list[dict]) -> dict:
    """n, how many held sides then lost, the mean return, and the clustered inference per calendar."""
    scored = [r for r in rows if r.get('return_pct') is not None]
    cals = sorted({r['session'][0] for r in scored if r.get('session')})
    return {'n': len(scored), 'pending': len(rows) - len(scored), 'held_lost': sum(r['held_lost'] for r in scored),
            'mean_return_pct': vt.mean_ci([r['return_pct'] for r in scored])['mean'],
            'clustered_by_calendar': {c: vt.clustered([(r['session'], r['return_pct'], r['held_lost']) for r in scored
                                                       if r.get('session') and r['session'][0] == c]) for c in cals}}


def judge(flagged: dict) -> str:
    """The plain-language read of the flagged calls, from the NYSE clustered interval only (the ETF and stock book)."""
    c = (flagged.get('clustered_by_calendar') or {}).get('nyse') or {}
    ci = c.get('mean_return_ci95') if c.get('status') == 'ok' else None
    if not flagged.get('n'):
        return 'none scored yet'
    if not ci:
        return 'too few to judge'
    if ci[1] < 0:
        return 'its warnings have been right: flagged positions went on to lose'
    if ci[0] > 0:
        return 'its warnings have not paid: flagged positions went on to gain'
    return 'no clear sign either way yet'


def by_model(rows: list[dict]) -> dict:
    """Per model that posted the reviews (ADR 0012's comparison): the flagged calls and the ``keep`` baseline, each as
    n, how many held sides then lost, the mean return and the NYSE clustered interval. Posts made before the analyst
    stamped its model (2026-10-13) read ``unrecorded``."""
    def slim(group):
        st = stats(group)
        nyse = st['clustered_by_calendar'].get('nyse') or {}
        return {'n': st['n'], 'pending': st['pending'], 'held_lost': st['held_lost'], 'mean_return_pct': st['mean_return_pct'],
                'nyse_mean_return_ci95': nyse.get('mean_return_ci95') if nyse.get('status') == 'ok' else None}
    return {m: {'calls': sum(r['model'] == m for r in rows),
                'flagged': slim([r for r in rows if r['model'] == m and r['verdict'] in FLAGGED]),
                'keep': slim([r for r in rows if r['model'] == m and r['verdict'] == 'keep'])}
            for m in sorted({r['model'] for r in rows})}


def build(posts: list[dict], runs: list[dict], bars, now: datetime) -> dict:
    """The record: per verdict and for ``flagged`` (watch + exit), ``judge``'s verdict, the newest flagged calls and
    every call scored (``ROWS``, oldest first; ``return_pct``, ``held_lost`` and ``session`` None while pending)."""
    rows, cache, failed = [], {}, []
    for c in calls(posts, runs):
        sym = bars_symbol(c['symbol'])
        if sym not in cache:
            try:
                df = bars(sym)
                cache[sym] = list(zip(df.index, df['close']))
            except Exception as e:
                cache[sym] = None
                failed.append(f'{sym}: {type(e).__name__}')
        s = score(c, cache[sym], now) if cache[sym] else None
        rows.append({**c, **(s or {'return_pct': None, 'held_lost': None, 'session': None})})
    flagged = stats([r for r in rows if r['verdict'] in FLAGGED])
    recent = [{k: r[k] for k in ('at', 'symbol', 'verdict', 'held', 'return_pct', 'held_lost', 'why')}
              for r in rows if r['verdict'] in FLAGGED][-RECENT:][::-1]
    return {'at': now.isoformat(timespec='seconds'), 'horizon_sessions': HORIZON, 'calls': len(rows),
            'flagged': flagged, 'verdict': judge(flagged), 'by_verdict': {v: stats([r for r in rows if r['verdict'] == v]) for v in VERDICTS},
            'by_model': by_model(rows),
            'recent_flagged': recent, 'bars_failed': failed[:10], 'basis': BASIS,
            ROWS: [{**r, 'session': r['session'] and [r['session'][0], str(r['session'][1])]} for r in rows]}


def _posts(state_dir: Path, kind: str = 'reviews') -> list[dict]:
    try:
        lines = (Path(state_dir) / HISTORY).read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get('kind') == kind:
            out.append(d)
    return out


def write(state_dir: Path, runs: list[dict], bars, now: datetime | None = None) -> dict:
    """Rebuild the record from the stored posts and write it (``FILE``): derived, so each run replaces it whole."""
    value = build(_posts(state_dir), runs, bars, now or datetime.now(timezone.utc))
    path = Path(state_dir) / FILE
    fsio.write_json_atomic(path, value, fsync=False)
    return value


def _load(state_dir: Path) -> dict | None:
    try:
        doc = json.loads((Path(state_dir) / FILE).read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def read(state_dir: Path) -> dict | None:
    """The record without its per-call rows (the analyst prompt's ``position_calls``)."""
    doc = _load(state_dir)
    return None if doc is None else {k: v for k, v in doc.items() if k != ROWS}


def read_rows(state_dir: Path) -> list[dict] | None:
    """Every scored call (``build``'s ``ROWS``) for ``/api/export?kind=review_calls``; None when the file is missing,
    unreadable or written before the rows were kept (the veto job rebuilds it hourly)."""
    rows = (_load(state_dir) or {}).get(ROWS)
    return rows if isinstance(rows, list) else None

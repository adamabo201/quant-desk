"""The AI forecaster blended with the market and recalibrated (#2983), exactly as ``ai_blend_preregistration.md``
fixes it. This module fits the two maps once; the scoring is ``lab.predmarkets.calibration.versus_raw``.

    python -m lab.research.studies.ai_blend --db scanners.sqlite --forecasts forecasts.json   # the one fit
    python -m lab.research.studies.ai_blend --forecasts forecasts.json                        # counts, any day
    python -m lab.research.studies.ai_blend --forecasts forecasts.json --look                 # once, from 2027-03-01

* **Fit set** (``fit_rows``): the forecaster's settled ``forecast_outcomes`` rows (the analyst's are left out) of a
  copy of the scanners database whose market settled before E8's window opened (``calibration.window_start`` of the
  saved ``GET /api/forecasts`` answer), one per market ticker, the earliest valid one. Each row's pair is the last
  two-sided mark before settlement (``engine._scoring_mark``), when the mid is sharpest. E8 never scores those
  outcomes.
* **Maps** (``fit``): the blend weight ``w`` on the grid 0, 0.1, ..., 1 by the lowest mean Brier (a tie to the smaller
  ``w``); the recalibration ``(alpha, beta)`` by the penalised log loss, BFGS from (0, 1). Under ``MIN_FIT`` tickers
  nothing is fitted; ``w = 0``, ``w = 1`` or an identity map is recorded and not tested.
* **Frozen**: the fit writes ``lab/results/ai_blend_fit.json`` once and refuses to write it again. The scored window
  opens at that file's first commit on ``origin/develop`` (``fitted_since``); nothing is counted or scored unless
  the working copy is that committed file and one commit there has ever touched it (``frozen``).

Measurement in shadow only: no trial, no verdict, no order; nothing the Kalshi demo trader reads changes here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from lab.paths import REPO
from lab.predmarkets import calibration as cal
from lab.research import registry

STUDY = 'ai_blend'
PREREG = 'lab/research/studies/ai_blend_preregistration.md'
RESULTS = registry.RESULTS
FIT_FILE = f'{STUDY}_fit.json'
FILE = f'{STUDY}.json'
REF = 'origin/develop'                    # where the fit file's commit is read: the record, not this checkout's HEAD
MIN_FIT = 10                              # tickers below which neither map is fitted
GRID = tuple(i / 10 for i in range(11))   # the blend weight's grid
PENALTY = 1.0                             # on alpha^2 + (beta - 1)^2: it weighs as one ticker
IDENTITY = 1e-6


def fit_rows(db: Path, start: str) -> list[tuple[str, float, float, int]]:
    """``(ticker, ai_p, market_p, outcome)`` of the fit set, by ticker: the forecaster's rows (an ``analyst-`` id is
    another forecaster's) with an outcome of 0 or 1 and both probabilities in [0, 1], resolved on a day before
    ``start``, one row per market ticker: the earliest valid one (``resolved_at``, then the lowest ``forecast_id``)."""
    con = sqlite3.connect(f'{Path(db).resolve().as_uri()}?mode=ro', uri=True)
    try:
        rows = con.execute('SELECT market, ai_p, market_p, outcome FROM forecast_outcomes WHERE outcome IN (0, 1) '
                           "AND ai_p IS NOT NULL AND market_p IS NOT NULL AND forecast_id NOT LIKE 'analyst-%' AND substr(resolved_at, 1, 10) < ? "
                           'ORDER BY resolved_at, forecast_id', (start,)).fetchall()
    finally:
        con.close()
    first: dict[str, tuple] = {}
    for market, p, mid, o in rows:
        if 0 <= p <= 1 and 0 <= mid <= 1:
            first.setdefault(str(market), (str(market), float(p), float(mid), int(o)))
    return [first[k] for k in sorted(first)]


def fit(rows: list[tuple[str, float, float, int]]) -> dict:
    """The two frozen maps from the fit set, with its ticker count and a sha256 of its pairs."""
    out = {'n': len(rows), 'sha256': hashlib.sha256(json.dumps(rows).encode()).hexdigest()}
    if len(rows) < MIN_FIT:
        why = {'tested': False, 'reading': f'not fitted: {len(rows)} tickers in the fit set, under {MIN_FIT}'}
        return out | {'blend': why, 'recalibration': why}
    brier = lambda w: sum(cal.brier(cal.blended(p, m, w), o) for _, p, m, o in rows) / len(rows)  # noqa: E731
    w = min(GRID, key=lambda g: (round(brier(g), 12), g))
    out['blend'] = {'w': w, 'tested': 0 < w < 1, 'fit_brier': brier(w), 'clipped_p_brier': brier(1.0), 'mid_brier': brier(0.0)}
    if w == 0:
        out['blend']['reading'] = "not tested: w = 0, the blend is the mid, which is E8's own question"
    if w == 1:
        out['blend']['reading'] = 'not tested: w = 1, the blend is the raw forecast clipped to [0.01, 0.99]'

    def loss(x):
        a, b = x
        return sum(cal.log_loss(cal.recalibrated(p, a, b), o, eps=1e-12) for _, p, _, o in rows) + PENALTY * (a ** 2 + (b - 1) ** 2)
    from scipy.optimize import minimize  # the research environment (requirements-research.txt); the scoring needs none
    best = minimize(loss, (0.0, 1.0), method='BFGS', options={'gtol': 1e-8})
    alpha, beta = (float(v) for v in best.x)
    same = abs(alpha) < IDENTITY and abs(beta - 1) < IDENTITY
    # The returned point is used whatever BFGS reports: at gtol 1e-8 it can stop on precision loss at the optimum.
    out['recalibration'] = {'alpha': alpha, 'beta': beta, 'tested': not same, 'converged': bool(best.success),
                            'gradient_norm': float(sum(g * g for g in best.jac) ** 0.5)}
    if same:
        out['recalibration']['reading'] = 'not tested: the fit is the identity, the recalibrated forecast is the raw one'
    return out


def _git(*args: str) -> str:
    return subprocess.run(['git', *args], cwd=REPO, capture_output=True, text=True, check=True,
                          env=os.environ | {'TZ': 'UTC'}).stdout.strip()


def fitted_since(path: Path) -> str | None:
    """The committer time (ISO, UTC) of the commit on ``REF`` that added the fit file, or None while it is not there:
    the scored window opens at it, whichever checkout reads it."""
    try:
        rel = str(Path(path).resolve().relative_to(REPO))
        out = _git('log', REF, '--diff-filter=A', '--date=format-local:%Y-%m-%dT%H:%M:%SZ', '--format=%cd', '--', rel).split()
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None
    return out[-1] if out else None


def frozen(path: Path) -> str | None:
    """None when the fit file in the working copy is the committed one and exactly one commit on ``REF`` has ever
    touched it; else why not. Git is the record: a file deleted and refitted, or edited by hand, is not the frozen
    fit, and nothing is counted or scored from it."""
    try:
        rel = str(Path(path).resolve().relative_to(REPO))
        commits = _git('log', REF, '--format=%H', '--', rel).split()
        if not commits:
            return f'{rel} is not committed on {REF} yet: no window'
        if len(commits) != 1:
            return f'{rel} was changed after its fit ({len(commits)} commits on {REF}): the maps are not the frozen ones'
        if _git('status', '--porcelain', '--', rel) or _git('diff', '--name-only', REF, '--', rel):
            return f'{rel} differs from its copy on {REF}'
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        return f'the commit record of {path} cannot be read ({type(e).__name__})'
    return None


def read(forecasts: list[dict], maps: dict | None, since: str | None, today: str, look: bool = False,
         since_missing: str = 'the fit file is not committed yet: no window') -> dict:
    """The measurement's state: before the fit is committed nothing is counted; then counts only; at the look
    (``look``, on or after ``BLEND_LOOK``) the statistic over tickers settled before ``today``."""
    out = {'study': STUDY, 'preregistration': PREREG, 'as_of': today, 'look_on': cal.BLEND_LOOK, 'mode': 'look' if look else 'interim'}
    if not maps or not since:
        return out | {'reading': 'not fitted yet' if not maps else since_missing, 'counts': None}
    rows = cal.in_window([f for f in forecasts or [] if isinstance(f, dict)], since[:10], today if look else None)
    return out | {'since': since, 'fit': {k: maps.get(k) for k in ('n', 'sha256', *cal.BLEND_METHODS)},
                  'counts': cal.versus_raw(rows, maps, since, look)}


def current(forecasts: list[dict], today: str, look: bool = False) -> dict:
    """``read`` on the committed fit (``lab/results/ai_blend_fit.json``): what ``job-review`` shows each week."""
    fit_path = RESULTS / FIT_FILE
    maps = json.loads(fit_path.read_text(encoding='utf-8')) if fit_path.exists() else None
    why = frozen(fit_path) if maps else None
    return read(forecasts, maps, None if why or not maps else fitted_since(fit_path), today, look,
                why or 'the fit file is not committed yet: no window')


def summary(res: dict) -> str:
    """One paragraph for the weekly review: counts only before the look."""
    head = '## AI forecast blended with the market and recalibrated (#2983, shadow)\n\n'
    c = res.get('counts')
    if c is None:
        return head + f"{res['reading'].capitalize()}: nothing is counted or scored."
    fit = res['fit']
    arms = '; '.join(f"{m} {'tested' if fit[m].get('tested') else fit[m].get('reading', 'not tested')}" for m in cal.BLEND_METHODS)
    line = (f"Window from {res['since']} (the fit's commit; {fit['n']} tickers in the fit set), counts only before the "
            f"look on or after {res['look_on']}: {c['n']} tickers settled in {c['clusters']} families; a pair before the "
            f"fit {c['before_fit']}; duplicates {c['duplicates']}; no history {c['no_history']}. Arms: {arms}.")
    if c.get('look'):
        fmt = lambda x: '—' if x is None else f'{x:+.4f}'  # noqa: E731
        line += ''.join(f" Look: {m} Brier minus raw {fmt(v['mean'])}, {c['look']['interval']:.1%} "
                        f"[{fmt(v['ci'][0])}, {fmt(v['ci'][1])}], against the mid {fmt(v['vs_mid'])} (raw "
                        f"{fmt(c['look']['raw_vs_mid'])}): {v['verdict']}." for m, v in c['look']['methods'].items() if v.get('ci'))
    return head + line


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}')
    ap.add_argument('--forecasts', type=Path, default=None, help='a saved GET /api/forecasts answer (required)')
    ap.add_argument('--db', type=Path, default=None, help='a copy of scanners.sqlite: fit the maps (once)')
    ap.add_argument('--look', action='store_true', help=f'the one look, on or after {cal.BLEND_LOOK}')
    args = ap.parse_args(argv)
    today = datetime.now(timezone.utc).date().isoformat()
    review = registry.holdout_review(STUDY) if args.look else None  # before any data is read
    if args.forecasts is None:
        raise SystemExit('refused: --forecasts is required (a saved GET /api/forecasts answer)')
    doc = json.loads(args.forecasts.read_text(encoding='utf-8'))
    forecasts = doc.get('forecasts') if isinstance(doc, dict) else doc
    fit_path, target = RESULTS / FIT_FILE, RESULTS / FILE
    if args.db is not None:
        if fit_path.exists():
            raise SystemExit(f'refused: {fit_path} exists; the maps are fitted once and never refitted')
        start = cal.window_start(forecasts or [])
        if start is None:
            raise SystemExit("refused: E8's window has not opened (no forecast has a history), so the fit set is undefined")
        fit_path.write_text(json.dumps({'study': STUDY, 'preregistration': PREREG, 'fitted_at': today,
                                        'e8_window_start': start, **fit(fit_rows(args.db, start))}, indent=1) + '\n',
                            encoding='utf-8')
        print(f'{STUDY}: maps fitted -> {fit_path}; commit it before anything is scored')
        return
    previous = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    if previous.get('mode') == 'look':
        raise SystemExit('refused: the look was taken once already')
    if args.look and today < cal.BLEND_LOOK:
        raise SystemExit(f'refused: the look is on or after {cal.BLEND_LOOK}')
    res = current(forecasts or [], today, args.look)
    if args.look and res.get('counts') is None:
        raise SystemExit(f"refused: {res['reading']}")
    if review:
        res['review'] = review
    target.write_text(json.dumps(res, indent=1) + '\n', encoding='utf-8')
    print(f"{STUDY}: {res['mode']} read {today} -> {target}")


if __name__ == '__main__':
    main()

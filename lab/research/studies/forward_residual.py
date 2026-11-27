"""Factor-adjusted forward returns per sleeve (#2984), exactly as ``forward_residual_preregistration.md`` fixes it:
an extension of the forward scorecard (E1, ``forward_scorecard.py``), which it reads and never edits.

    python -m lab.research.studies.forward_residual            # an interim read: the frozen fit, counts, sessions needed
    python -m lab.research.studies.forward_residual --look     # after E1's one look, once: the residual statistics

* **Factors** (``factor_spans``), per span of days, both in excess of T-bills (FRED DTB3): Market, the sleeve's
  benchmark; Trend, the benchmark held while its close is above its own 200-close average (the signal at a day's
  close held over the next day), else T-bills.
* **The fit** (``fit_sleeve``) reads backtest data only: the stored stressed holdout returns at their own spacing
  (``robustness.holdout_returns``), OLS on Market and Trend. The first read writes each sleeve's exposures to
  ``lab/results/forward_residual_fit.json``; an entry there is never recomputed (``fits``), and no entry is added
  once E1's look exists. The look refuses a fit file that is not committed unchanged with its last commit older than
  E1's look (``frozen_before``), or that was fitted at another ``DATA_VERSION``: the exposures are frozen in git before
  a forward session is regressed.
* **Interim reads** copy E1's counts, status and raw sessions still needed from ``lab/results/forward_scorecard.json``
  and add the residual's sessions still needed (``residual_needed``). No forward return is read.
* **The look** runs only on E1's look file, for the rows E1 computed figures for, on the same observations
  (``look_row`` refuses a record whose observation count or compounded return is not E1's).

Output: ``lab/results/forward_residual.json`` and ``.md``. Measurement only: no trial row, no holdout, no verdict, and
nothing here is read by the trader, the gate or the service.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.accounting import fill_nav
from lab.data import loaders as data
from lab.paths import REPO, WAREHOUSE
from lab.research import registry, robustness
from lab.research.studies import forward_scorecard as fs

STUDY = 'forward_residual'
PREREG = 'lab/research/studies/forward_residual_preregistration.md'
RESULTS = registry.RESULTS
FILE = f'{STUDY}.json'
FIT_FILE = f'{STUDY}_fit.json'
SMA = 200       # closes in the trend rule's average (Faber 2007)
MIN_SPANS = 20  # usable fit spans below which there is no fit (the 2026-11-23 amendment)
NO_FACTORS = 'the benchmark is T-bills: no market or trend factor, the residual is the raw excess'
TREND_DROPPED = 'the trend signal never changes in the fit window, so Trend cannot be told from Market: dropped, b_t = 0'


# ---------------------------------------------------------------- factors

def factor_spans(close: pd.Series, cash, spans: list[tuple[str, str]]) -> list[tuple[float, float, float, float] | None]:
    """Per span ``(d0, d1]``: ``(market, trend, rf, share of its days with the signal on)``, market and trend in excess
    of T-bills, each compounded over the span as E1 compounds a comparator. ``cash(ordinal0, ordinal1)``:
    ``drift.accrual``. None where the closes or DTB3 do not cover the span."""
    s = close.dropna()
    ret = s.pct_change()
    held = (s > s.rolling(SMA).mean()).shift(1, fill_value=False)  # the signal at t's close, held over t + 1
    out = []
    for d0, d1 in spans:
        a, b = pd.Timestamp(d0), pd.Timestamp(d1)
        market = fs.span_close(s, d0, d1)
        rf = cash(a.toordinal(), b.toordinal())
        days = s.index[(s.index > a) & (s.index <= b)]
        if market is None or rf is None or s.index.max() < b or s.loc[:a].empty:
            out.append(None)
            continue
        growth, prev, on = 1.0, s.loc[:a].index[-1], 0
        for d in days:
            leg = ret[d] if held[d] else cash(prev.toordinal(), d.toordinal())
            if leg is None:
                growth = None
                break
            growth, prev, on = growth * (1 + leg), d, on + bool(held[d])
        out.append(None if growth is None else (market - rf, growth - 1 - rf, rf, on / len(days) if len(days) else 0.0))
    return out


# ---------------------------------------------------------------- the fit (backtest only)

def fit_sleeve(result: dict | None, results: Path, benchmark: str | None, close: pd.Series | None, cash,
               pin: dict | None) -> dict:
    """One sleeve's frozen exposures from its stored stressed holdout returns, or why there is none."""
    series, source, step = robustness.holdout_returns((result or {}).get('holdout') or {}, results)
    if series is not None and benchmark == fs.TBILLS:
        return {'reading': 'no factors', 'reason': NO_FACTORS}
    if series is None or close is None:
        return {'reading': 'no fit', 'reason': source if series is None else 'no benchmark series'}
    days = [d.date().isoformat() for d in series.index]
    spans = list(zip(days[:-1], days[1:]))
    rows = [(float(r), *f) for r, f in zip(series.to_numpy()[1:], factor_spans(close, cash, spans)) if f is not None]
    if len(rows) < MIN_SPANS:
        return {'reading': 'no fit', 'reason': f'{len(rows)} usable fit spans, under {MIN_SPANS}', 'source': source}
    r, market, trend, rf, on = (np.array(c, dtype=float) for c in zip(*rows))
    y = r - rf
    dropped = bool(np.all(on == 1.0) or np.all(on == 0.0))
    x = np.column_stack([np.ones(len(y)), market] if dropped else [np.ones(len(y)), market, trend])
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    e = y - x @ beta
    se = np.sqrt(np.diag(float(e @ e) / (len(y) - x.shape[1]) * np.linalg.inv(x.T @ x)))
    b_t, se_t = (0.0, None) if dropped else (float(beta[2]), float(se[2]))
    resid = y - beta[1] * market - b_t * trend
    sd = float(resid.std(ddof=1))
    inputs = json.dumps([spans, [round(v, 10) for v in r], [round(v, 10) for v in market], [round(v, 10) for v in trend]])
    out = {'benchmark': benchmark, 'a': float(beta[0]), 'b_m': float(beta[1]), 'b_t': b_t, 'se_m': float(se[1]),
           'se_t': se_t, 'signal_on_share': float(on.mean()), 'window': [days[0], days[-1]], 'spans': len(rows),
           'sessions_per_return': step, 'source': source,
           'residual_ir_per_span': float(resid.mean() / sd) if sd > 0 else None,
           'variance_share_in_fit': float(1 - resid.var(ddof=1) / y.var(ddof=1)) if y.var(ddof=1) > 0 else None,
           'inputs_sha256': hashlib.sha256(inputs.encode()).hexdigest(), 'data_version': data.DATA_VERSION,
           'e1_pin': {k: (pin or {}).get(k) for k in ('hash', 'commit')}}
    return out | ({'trend': TREND_DROPPED} if dropped else {})


def fits(previous: dict, e1: dict, compute) -> dict:
    """Every E1 row's fit: a stored entry is kept as it is (frozen), a missing one is ``compute(row)``."""
    out = dict(previous)
    for row in e1.get('rows') or []:
        if row['sleeve'] not in out:
            out[row['sleeve']] = compute(row)
    return out


def residual_needed(fit: dict, prediction: dict, valued: int, record_ppy: int, raw: dict | None = None) -> dict:
    """E1's statistic 7 on the fit window's residual information ratio per span: sessions still needed at 100% and
    50% of it, in NYSE sessions, minus valued sessions so far in the same units. With no factors the residual is the
    raw excess, so the figure is E1's own (``raw``)."""
    if fit.get('reading') == 'no factors':
        return raw or {'reading': 'no prediction', 'basis': fit.get('reason')}
    ir, ppy = fit.get('residual_ir_per_span'), prediction.get('periods_per_year')
    if 'b_m' not in fit or not ppy or fs.min_trl(ir) is None:
        return {'reading': 'no prediction', 'basis': fit.get('reason') or 'fit residual information ratio at or below zero'}
    out = {'basis': f"{FIT_FILE} residual_ir_per_span {ir:.6f} over {fit['sessions_per_return']}-session spans, {fs.FAT_TAILS}",
           'units': 'NYSE sessions'}
    so_far = valued * fs.SESSIONS_PER_YEAR / record_ppy
    for share in fs.DECAY:
        need = fs.min_trl(ir * share) * fit['sessions_per_return'] * fs.SESSIONS_PER_YEAR / ppy
        out[f'at_{round(share * 100)}pct'] = max(0, math.ceil(need - so_far))
    return out


# ---------------------------------------------------------------- the look

def residual_statistics(obs: list[tuple[str, str, float]], fit: dict, close: pd.Series | None, cash, ppy: int) -> dict:
    """The pre-registered statistic on E1's observations: the residual's annualised mean, HAC t, information ratio and
    the share of the raw excess's variance the factors explain (unclipped)."""
    spans = [(a, b) for a, b, _ in obs]
    rf = [cash(date.fromisoformat(a).toordinal(), date.fromisoformat(b).toordinal()) for a, b in spans]
    if not obs or any(v is None for v in rf):
        return {'reading': 'unavailable: DTB3 does not cover the window'}
    raw = np.array([o[2] for o in obs]) - np.array(rf)
    if 'b_m' in fit:
        f = factor_spans(close, cash, spans)
        if any(v is None for v in f):
            return {'reading': 'unavailable: the benchmark closes do not cover the window'}
        resid = raw - fit['b_m'] * np.array([v[0] for v in f]) - fit['b_t'] * np.array([v[1] for v in f])
    else:
        resid = raw
    var = float(raw.var(ddof=1)) if len(raw) > 1 else 0.0
    return {'observations': len(obs), 'annualisation': ppy, 'mean_ann': float(resid.mean() * ppy), 'hac_t': fs._t(resid),
            'information_ratio': fs._ann_ratio(resid, ppy),
            'variance_share': float(1 - resid.var(ddof=1) / var) if var > 0 else None,
            'raw_excess_mean_ann': float(raw.mean() * ppy), 'raw_excess_hac_t': fs._t(raw)}


def look_row(row: dict, fit: dict, records: list[dict], pin: dict | None, pause: dict | None, close, cash) -> dict | str:
    """One sleeve's residual figures at the look, only where E1's look computed figures (trusted, no later look of its
    own), on E1's own observations; a sleeve with no exposures says so."""
    if not isinstance(row.get('figures'), dict):
        return f"as E1: {row.get('figures')}"
    if fit.get('reading') == 'no fit':
        return f"no fit: {fit.get('reason')}"
    start, end = row['window']
    rec = fs.sleeve_record(records, row['sleeve'], start, end, pin, pause)
    obs = fs.observations(rec['points'])
    total, e1_total = fs._chain([o[2] for o in obs]), row['figures'].get('fill_nav_return')
    if len(obs) != row['figures'].get('observations') or e1_total is None or abs(total - e1_total) > 1e-9:
        raise SystemExit(f"refused, nothing written: {row['sleeve']} has {len(obs)} observations compounding to "
                         f"{total:.8f}, E1's look had {row['figures'].get('observations')} and {e1_total}: read the "
                         f"records E1's look read")
    return residual_statistics(obs, fit, close, cash, fs.periods_per_year(rec)) | (
        {'note': NO_FACTORS} if 'b_m' not in fit else {})


# ---------------------------------------------------------------- the freeze

def frozen_before(path: Path, day: str) -> str | None:
    """None when ``path`` is committed, unchanged in the working tree, and last changed by a commit before ``day``
    (E1's look); else why not. Git is the record: a fit written and read by one session without a commit is not
    frozen, and neither is one edited on or after the day E1 looked."""
    def git(*args):
        return subprocess.run(['git', *args], cwd=REPO, capture_output=True, text=True, check=True,
                              env=os.environ | {'TZ': 'UTC'}).stdout.strip()
    try:
        rel = str(Path(path).resolve().relative_to(REPO))
        if not git('ls-files', '--', rel):
            return f'{rel} is not committed'
        if git('status', '--porcelain', '--', rel):
            return f'{rel} differs from its committed copy'
        last = git('log', '-1', '--date=format-local:%Y-%m-%d', '--format=%cd', '--', rel)  # the UTC day, as E1's as_of
        if not last or last >= day:
            return f"{rel} was last committed on {last or 'no date'}, not before E1's look on {day}"
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        return f'the commit record of {path} cannot be read ({type(e).__name__})'
    return None


# ---------------------------------------------------------------- the run

def scorecard(e1: dict, fitted: dict, today: str, figures=None) -> dict:
    """Every E1 row with its fit and both sessions-still-needed figures; ``figures(row, fit)`` at the look only."""
    rows = []
    for row in e1.get('rows') or []:
        fit = fitted.get(row['sleeve']) or {'reading': 'no fit', 'reason': 'not fitted'}
        own_look = (fs.OWNED.get(row['sleeve']) or {}).get('own_look')
        rows.append({'sleeve': row['sleeve'], 'benchmark': row.get('benchmark'), 'status': row.get('status'),
                     'counts': row.get('counts'), 'fit': fit,
                     'sessions_still_needed': {
                         'raw_excess': row.get('sessions_still_needed'),
                         'residual': ({'reading': f'counts only here: its figures wait for its own look ({own_look})'}
                                      if own_look else residual_needed(
                                          fit, row.get('prediction') or {}, (row.get('counts') or {}).get('valued_sessions') or 0,
                                          row.get('annualisation') or fs.SESSIONS_PER_YEAR, row.get('sessions_still_needed')))},
                     'figures': figures(row, fit) if figures else fs.WITHHELD})
    return {'study': STUDY, 'preregistration': PREREG, 'mode': 'look' if figures else 'interim', 'as_of': today,
            'e1': {'file': f'lab/results/{fs.FILE}', 'mode': e1.get('mode'), 'as_of': e1.get('as_of'),
                   'window': e1.get('window'), 'through': e1.get('through')},
            'fit_file': f'lab/results/{FIT_FILE}', 'rows': rows}


def look_gaps(res: dict) -> list[str]:
    """Every residual the look could not compute for want of a comparator: nothing is written while any is listed."""
    return [r['sleeve'] for r in res['rows'] if isinstance(r['figures'], dict)
            and str(r['figures'].get('reading', '')).startswith('unavailable')]


def write_markdown(res: dict, path: Path) -> None:
    need = lambda d: f"{d['at_100pct']} / {d['at_50pct']}" if d and 'at_100pct' in d else (d or {}).get('reading', '-')
    lines = [f"# Factor-adjusted forward returns per sleeve ({res['mode']} read, {res['as_of']})", '',
             f"Pre-registration: `{res['preregistration']}` (#2984), beside the forward scorecard "
             f"(`{res['e1']['file']}`, {res['e1']['mode']} read {res['e1']['as_of']}). Exposures are fitted on each "
             f"stored holdout and frozen in `{res['fit_file']}`. "
             + ('No residual, mean or t before the look.' if res['mode'] == 'interim'
                else 'Residual figures only where E1 computed figures.'), '',
             '| sleeve | benchmark | status | b market (se) | b trend (se) | fit spans | signal on | raw: still needed '
             '100% / 50% | residual: still needed 100% / 50% | residual mean (ann) | HAC t | variance explained |',
             '|---|---|---|---|---|---|---|---|---|---|---|---|']
    for r in res['rows']:
        f, g = r['fit'], r['figures'] if isinstance(r['figures'], dict) else {}
        beta = lambda b, se: f"{f[b]:.3f} ({fs._f(f.get(se))})" if b in f else f.get('reading', '-')
        lines.append(f"| {r['sleeve']} | {r['benchmark'] or '-'} | {r['status']} | {beta('b_m', 'se_m')} | {beta('b_t', 'se_t')} | "
                     f"{fs._f(f.get('spans'), '{}')} | {fs._f(f.get('signal_on_share'), '{:.0%}')} | "
                     f"{need(r['sessions_still_needed']['raw_excess'])} | {need(r['sessions_still_needed']['residual'])} | "
                     f"{fs._f(g.get('mean_ann'), '{:.2%}')} | {fs._f(g.get('hac_t'), '{:.2f}')} | "
                     f"{fs._f(g.get('variance_share'), '{:.0%}')} |")
    lines += ['', 'Notes:']
    lines += [f"- {r['sleeve']}: {r['fit'].get('reason') or r['fit'].get('trend') or 'fitted'}"
              + (f"; {r['figures']}" if isinstance(r['figures'], str) and res['mode'] == 'look' else '') for r in res['rows']]
    lines += ['', 'How to read it: for a trend sleeve the trend factor is close to its own rule, so removing it removes '
              'most of the strategy by construction; a residual near zero there means "this sleeve is the factor", not '
              '"no skill". The exposures and the residual\'s sessions still needed are fitted on the holdout itself, so '
              'they are noisy in both directions. Measurement only: no figure here is a bar for a verdict, a cap or a '
              'kill.']
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}')
    ap.add_argument('--look', action='store_true', help="after E1's one look, once")
    ap.add_argument('--warehouse', type=Path, default=WAREHOUSE)
    ap.add_argument('--live', type=Path, default=None, help='a directory holding valuations.jsonl, instead of the warehouse')
    args = ap.parse_args(argv)
    today = datetime.now(timezone.utc).date().isoformat()
    review = registry.holdout_review(STUDY) if args.look else None
    e1_path, target, fit_path = RESULTS / fs.FILE, RESULTS / FILE, RESULTS / FIT_FILE
    if not e1_path.exists():
        raise SystemExit(f'refused: {e1_path} is missing; run the forward scorecard first')
    e1 = json.loads(e1_path.read_text(encoding='utf-8'))
    previous = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    if previous.get('mode') == 'look':
        raise SystemExit('refused: the look was taken once already')
    if args.look and e1.get('mode') != 'look':
        raise SystemExit("refused: the residual look runs on E1's look, which has not been taken")
    from lab.research import drift
    cash = drift.accrual(drift.tbill(today))
    closes: dict = {}

    def close(symbol):
        if symbol in (None, fs.TBILLS):
            return None
        if symbol not in closes:
            closes[symbol] = data.bars(symbol, refresh=True)['close']
        return closes[symbol]

    def compute(row):
        p = RESULTS / f"{row['sleeve']}.json"
        result = json.loads(p.read_text(encoding='utf-8')) if p.exists() and row['sleeve'] not in fs.OWNED else None
        return fit_sleeve(result, RESULTS, row.get('benchmark'), close(row.get('benchmark')), cash,
                          (e1.get('pins') or {}).get(row['sleeve']))

    stored = json.loads(fit_path.read_text(encoding='utf-8')) if fit_path.exists() else {}
    fitted = fits(stored.get('sleeves') or {}, e1, compute)
    if fitted != (stored.get('sleeves') or {}):
        if e1.get('mode') == 'look':
            raise SystemExit(f"refused: no exposure is fitted once E1's look exists; {fit_path} had to be committed "
                             f'from an interim read before it')
        fit_path.write_text(json.dumps({'study': STUDY, 'preregistration': PREREG, 'fitted_at': stored.get('fitted_at') or today,
                                        'e1': {k: e1.get(k) for k in ('mode', 'as_of', 'through')}, 'sleeves': fitted},
                                       indent=1) + '\n', encoding='utf-8')
    if args.look:
        why = frozen_before(fit_path, e1.get('as_of') or '')
        moved = sorted(n for n, f in fitted.items() if 'b_m' in f and f.get('data_version') != data.DATA_VERSION)
        if why or moved:
            raise SystemExit('refused, nothing written: ' + (why or f"fitted at another DATA_VERSION than {data.DATA_VERSION}: "
                                                             f"{', '.join(moved)}; the factors would differ between the fit and the window"))
    figures = None
    if args.look:
        from lab.trading import live  # import only: lab/trading is read-only here
        records = fill_nav.read(args.live) if args.live is not None else fs.records_from_warehouse(args.warehouse)
        if records is None:
            raise SystemExit('refused: no valuation series read (build the warehouse with --pull)')
        figures = lambda row, fit: look_row(row, fit, records, (e1.get('pins') or {}).get(row['sleeve']),
                                            live.SLEEVE_PAUSES.get(row['sleeve']), close(row.get('benchmark')), cash)
    res = scorecard(e1, fitted, today, figures)
    gaps = look_gaps(res)
    if gaps:
        raise SystemExit(f"refused, nothing written: the look's factors do not cover the window: {', '.join(gaps)}")
    if review:
        res['review'] = review
    target.write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(f"{STUDY}: {res['mode']} read {today}, {len(res['rows'])} sleeves -> {target}")


if __name__ == '__main__':
    main()

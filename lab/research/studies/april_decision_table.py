"""The April 2027 decision table (E4, #2799): how likely each outcome of ADR 0025's 126-session test is, with and
without an edge, fixed from the backtest before the result exists.

    python -m lab.research.studies.april_decision_table      # prints the tables ADR 0041 carries, word for word

Inputs, read-only: etf-sma-trend's stored holdout (``lab/results/etf-sma-trend.json``, ``holdout.stress``: the
stressed-cost Sharpe and volatility, the maximum drawdown and the downsampled ``equity`` series). Nothing else: no
live record, no valuation, no fill, no backtest run and no holdout look. The equity series is pinned by its sha256
(``EQUITY_SHA256``): another series is another table, and the script refuses it.

Two models, both named on every number they produce:
* **bootstrap** (the main table): a stationary bootstrap (Politis & Romano 1994, ``stats.stationary_bootstrap_indices``)
  of the stored series' 5-session returns, demeaned and shifted to the hypothesis's Sharpe, 25 steps (125 sessions),
  ``REPS`` paths, ``SEED``. It keeps the backtest's fat tails and its runs of good and bad weeks.
* **normal**: independent normal daily returns at the stored volatility, 126 sessions (the forward plan's arithmetic,
  ``docs/research/2026-11-14-forward-plan.md`` research question 1).

Hypotheses on the raw fill-NAV return (what ADR 0025 measures): **edge** = annual Sharpe ``EDGE`` (0.6, the forward
plan's figure, about 62% of the stored 0.97, inside its 40% to 75% decay range); **no edge** = Sharpe 0. Report only:
no trial row, no results file, nothing read by the trader, the gate or the service.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from lab.paths import REPO
from lab.research import registry
from lab.research.discovery import stats
from lab.research.studies.forward_scorecard import TRACK_T, min_trl

RESULT = registry.RESULTS / 'etf-sma-trend.json'
ADR = REPO / 'docs/decisions/0041-april-2027-decision-table.md'
EQUITY_SHA256 = '8f1471cbe226340392105dab807c96e5b0ec6acc655b2715ccd8ae95c7b76890'
SEED = 20261116
REPS = 20_000
MEAN_BLOCK = 4.0                      # steps of 5 sessions: about a month, so trend regimes stay together
SESSIONS = 126                        # ADR 0025's window
SESSIONS_PER_YEAR = 252
EDGE = 0.6                            # annual Sharpe of the raw fill-NAV return with an edge
KEEP = (0.40, 0.75, 1.0)              # sensitivity: share of the stored Sharpe kept live (forward plan question 3)
BANDS = (-0.05, 0.0, 0.03, 0.06)      # cut points of the 126-session fill-NAV return
CHECKPOINTS = (20, 40, 60, 90, 126)   # sessions at which the drawdown limit is read
PRIORS = (0.5, 0.25)                  # ADR 0025's "about even"; a lower one after E2's luck hurdle
# Proposed action per band when live behaves like the backtest (the behaviour checks pass). ADR 0025 is the rule:
# fill NAV > 0 keeps the money goal (go), else it is dropped (stop); the table follows it in every band.
ACTIONS = ('stop', 'stop', 'go', 'go', 'go')


# ---------------------------------------------------------------- inputs

def equity_hash(equity: list) -> str:
    return hashlib.sha256(json.dumps(equity, separators=(',', ':')).encode()).hexdigest()


def load(path: Path = RESULT, pin: str | None = EQUITY_SHA256) -> dict:
    """The stored stressed holdout: step returns on its full-step grid, step length, volatility, Sharpe, max DD."""
    holdout = json.loads(path.read_text(encoding='utf-8'))['holdout']
    stress, equity = holdout['stress'], holdout['equity']
    if pin is not None and equity_hash(equity) != pin:
        raise SystemExit(f'{path}: the stored equity series is not the one this table was fixed on '
                         f'(sha256 {equity_hash(equity)[:12]}, pinned {pin[:12]}); a new series is a new table')
    days = int(stress['days'])
    step = max(1, days // 400)        # metrics.equity_curve's step (400 points)
    levels = np.array([v for _, v in equity], dtype=float)
    r = levels[1:] / levels[:-1] - 1
    if (days - 1) % step:
        r = r[:-1]                    # the last point closes a short step; keep full steps only
    return {'returns': r, 'step': step, 'vol': float(stress['vol']), 'sharpe': float(stress['sharpe']),
            'max_dd': float(stress['max_dd']), 'start': stress['start'], 'end': stress['end']}


# ---------------------------------------------------------------- models

def _phi(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2))


def _edges() -> list[tuple[float, float]]:
    cuts = (-math.inf, *BANDS, math.inf)
    return list(zip(cuts[:-1], cuts[1:]))


def normal_bands(sharpe: float, vol: float, n: int = SESSIONS) -> list[float]:
    """P(each band) of the n-session return under independent normal daily returns (sum of daily returns)."""
    years = n / SESSIONS_PER_YEAR
    mu, sd = sharpe * vol * years, vol * math.sqrt(years)
    return [_phi((b - mu) / sd) - _phi((a - mu) / sd) for a, b in _edges()]


def paths(base: dict, sharpe: float, reps: int = REPS, seed: int = SEED) -> np.ndarray:
    """(reps, steps) step returns: the stored series demeaned, shifted to ``sharpe``, stationary-bootstrapped."""
    r, step = base['returns'], base['step']
    steps = round(SESSIONS / step)
    x = r - r.mean()
    shift = sharpe * r.std(ddof=1) / math.sqrt(SESSIONS_PER_YEAR / step)
    idx = stats.stationary_bootstrap_indices(len(x), steps, reps, MEAN_BLOCK, np.random.default_rng(seed))
    return x[idx] + shift


def bootstrap_bands(sim: np.ndarray) -> list[float]:
    total = np.prod(1 + sim, axis=1) - 1
    return [float(np.mean((total > a) & (total <= b))) for a, b in _edges()]


def drawdowns(sim: np.ndarray) -> np.ndarray:
    """Worst drawdown so far after each step, (reps, steps), as a negative fraction."""
    eq = np.cumprod(1 + sim, axis=1)
    peak = np.maximum.accumulate(np.maximum(eq, 1.0), axis=1)
    return np.minimum.accumulate(eq / peak - 1, axis=1)


def realized_vol(sim: np.ndarray, step: int) -> np.ndarray:
    return sim.std(axis=1, ddof=1) * math.sqrt(SESSIONS_PER_YEAR / step)


def posterior(prior: float, lr: float) -> float:
    return prior * lr / (prior * lr + 1 - prior)


# ---------------------------------------------------------------- the table

def table(base: dict) -> dict:
    step, years = base['step'], SESSIONS / SESSIONS_PER_YEAR
    edge, none = paths(base, EDGE), paths(base, 0.0)
    pe, p0 = bootstrap_bands(edge), bootstrap_bands(none)
    ne, n0 = normal_bands(EDGE, base['vol']), normal_bands(0.0, base['vol'])
    rows = []
    for (a, b), x1, x0, y1, y0, action in zip(_edges(), pe, p0, ne, n0, ACTIONS):
        lr = x1 / x0
        rows.append({'band': (a, b), 'edge': x1, 'none': x0, 'lr': lr,
                     'posterior': [posterior(p, lr) for p in PRIORS],
                     'normal': (y1, y0, y1 / y0), 'action': action})
    dd_e, dd_0 = drawdowns(edge), drawdowns(none)
    limits = []
    for s in CHECKPOINTS:
        k = min(round(s / step), dd_e.shape[1]) - 1
        l95, l99 = (float(np.quantile(dd_e[:, k], q)) for q in (0.05, 0.01))
        limits.append({'session': s, 'step': k, 'l95': l95, 'l99': l99})

    def crossed(dd: np.ndarray, key: str) -> float:
        hit = np.zeros(dd.shape[0], dtype=bool)
        for lim in limits:
            hit |= dd[:, lim['step']] < lim[key]
        return float(hit.mean())

    vol_e = realized_vol(edge, step)
    vol_band = (float(np.quantile(vol_e, 0.01)), float(np.quantile(vol_e, 0.99)))
    vol_0 = realized_vol(none, step)
    positive = {'edge': sum(pe[2:]), 'none': sum(p0[2:]), 'normal_edge': sum(ne[2:]), 'normal_none': sum(n0[2:])}
    sens = []
    for keep in KEEP:
        sr = keep * base['sharpe']
        pb = bootstrap_bands(paths(base, sr))
        nb = normal_bands(sr, base['vol'])
        sens.append({'keep': keep, 'sharpe': sr, 'boot_pos': sum(pb[2:]), 'boot_lr': sum(pb[2:]) / positive['none'],
                     'norm_pos': sum(nb[2:]), 'norm_lr': sum(nb[2:]) / positive['normal_none']})
    return {
        'base': base, 'rows': rows, 'positive': positive, 'limits': limits,
        'crossed': {'edge95': crossed(dd_e, 'l95'), 'none95': crossed(dd_0, 'l95'),
                    'edge99': crossed(dd_e, 'l99'), 'none99': crossed(dd_0, 'l99')},
        'vol': {'band': vol_band, 'none_outside': float(np.mean((vol_0 < vol_band[0]) | (vol_0 > vol_band[1])))},
        'tracking_false_alarm': _phi(-TRACK_T),
        'autocorr': float(np.corrcoef(base['returns'][:-1], base['returns'][1:])[0, 1]),
        'spread_ratio': float(np.std(np.prod(1 + none, axis=1) - 1) / (base['vol'] * math.sqrt(years))),
        'se_sharpe': math.sqrt(SESSIONS_PER_YEAR / SESSIONS),
        'min_trl': min_trl(EDGE / math.sqrt(SESSIONS_PER_YEAR)),
        'sensitivity': sens,
    }


# ---------------------------------------------------------------- rendering

def _pct(x: float, d: int = 0) -> str:
    return f'{x * 100:.{d}f}%'


def _signed(x: float) -> str:
    return '0' if x == 0 else f'{x * 100:+.0f}%'


def _band(a: float, b: float) -> str:
    """A band is above its lower cut, up to and including its upper one."""
    if a == -math.inf:
        return f'{_signed(b)} or worse'
    if b == math.inf:
        return f'above {_signed(a)}'
    return f'{_signed(a)} to {_signed(b)}'


def render(t: dict) -> str:
    b = t['base']
    years = SESSIONS / SESSIONS_PER_YEAR
    out = ['| Fill-NAV return over 126 sessions | Realized Sharpe about | P(with edge) | P(no edge) | Likelihood ratio '
           '| P(edge) after, prior 50% / 25% | ADR 0025 | Proposed |',
           '|---|---|---:|---:|---:|---|---|---|']
    for r in t['rows']:
        a, z = r['band']
        lo = '' if a == -math.inf else f'{a / years / b["vol"]:.1f}'
        hi = '' if z == math.inf else f'{z / years / b["vol"]:.1f}'
        sharpe = f'{lo} to {hi}' if lo and hi else (f'{hi} or less' if hi else f'above {lo}')
        adr = 'drop the goal' if z <= 0 else 'keep the goal'
        post = ' / '.join(_pct(p) for p in r['posterior'])
        out.append(f'| {_band(a, z)} | {sharpe} | {_pct(r["edge"])} | {_pct(r["none"])} | {r["lr"]:.2f} | {post} '
                   f'| {adr} | **{r["action"]}** |')
    p = t['positive']
    out += ['', f'All of "positive" (ADR 0025\'s test): {_pct(p["edge"])} with an edge, {_pct(p["none"])} without, '
            f'likelihood ratio {p["edge"] / p["none"]:.2f} (normal model: {_pct(p["normal_edge"])}, '
            f'{_pct(p["normal_none"])}, {p["normal_edge"] / p["normal_none"]:.2f}).', '',
            '| Band | Normal model: P(with edge) | P(no edge) | Likelihood ratio |', '|---|---:|---:|---:|']
    for r in t['rows']:
        y1, y0, lr = r['normal']
        out.append(f'| {_band(*r["band"])} | {_pct(y1)} | {_pct(y0)} | {lr:.2f} |')
    out += ['', '| Sessions into the window | Drawdown limit, 95% of edge paths stay above | 99% stay above '
            '| 99% limit / holdout max drawdown |', '|---:|---:|---:|---:|']
    for lim in t['limits']:
        out.append(f'| {lim["session"]} | {_pct(lim["l95"], 1)} | {_pct(lim["l99"], 1)} '
                   f'| {lim["l99"] / b["max_dd"]:.2f}x |')
    c, v = t['crossed'], t['vol']
    out += ['', f'Crossing any 99% limit: {_pct(c["edge99"], 1)} of edge paths, {_pct(c["none99"], 1)} of no-edge '
            f'paths; any 95% limit: {_pct(c["edge95"], 1)} and {_pct(c["none95"], 1)}. '
            f'Realized volatility over the window, 98% range: {_pct(v["band"][0], 1)} to {_pct(v["band"][1], 1)} '
            f'(stored {_pct(b["vol"], 1)}); {_pct(v["none_outside"], 1)} of no-edge paths fall outside. '
            f'Tracking "behind the replay" (E1, t <= -{TRACK_T:g}) by chance when live tracks: about '
            f'{_pct(t["tracking_false_alarm"], 1)}.', '',
            '| Share of the stored Sharpe kept live | Sharpe | P(positive), bootstrap | Likelihood ratio '
            '| P(positive), normal | Likelihood ratio |', '|---:|---:|---:|---:|---:|---:|']
    for s in t['sensitivity']:
        out.append(f'| {_pct(s["keep"])} | {s["sharpe"]:.2f} | {_pct(s["boot_pos"])} | {s["boot_lr"]:.2f} '
                   f'| {_pct(s["norm_pos"])} | {s["norm_lr"]:.2f} |')
    out += ['', f'The stored 5-session returns have a lag-one autocorrelation of {t["autocorr"]:.2f}, so the '
            f'spread of the half-year return in the bootstrap is {t["spread_ratio"]:.2f}x that of the normal model. Standard '
            f'error of an annual Sharpe over 126 sessions: {t["se_sharpe"]:.2f}. Sessions needed to tell a Sharpe of '
            f'{EDGE} from zero at 95% (normal moments): about {t["min_trl"]:,.0f}.']
    return '\n'.join(out)


def main(argv=None) -> None:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    print(render(table(load())))


if __name__ == '__main__':
    main()

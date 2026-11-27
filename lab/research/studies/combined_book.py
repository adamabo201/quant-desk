"""Combined-book backtest (E3, #2798): the book ``live.passing()`` and ``apply_caps`` build, its sleeve correlations and
the number of independent effects in it.

    python -m lab.research.studies.combined_book     # the pre-registered run

Experiment ``lab/experiments/combined-book.toml`` (pre-registered; its [fixed] table is the spec). It reads
``lab/trading/live.py`` (``passing``, ``holdout_sharpe``, ``promoted_weights``, ``allocation_view``) and edits nothing
there. Each sleeve is re-simulated with ``registry.simulate`` at its recorded selected configuration and stressed cost,
on prices cut at the earliest recorded holdout end, so no session after the recorded looks reaches a strategy; no
holdout runs and no sleeve's state is written. Every session of the window was already seen by a look or study of each
sleeve: the result is "seen through its components", never holdout evidence.

* **Sessions.** etf-sma-trend's NYSE days; a crypto sleeve's calendar-day returns compound onto them (``to_sessions``).
* **Books.** Constant mix rebalanced each session, the cross-sleeve rebalance charged at each sleeve's stressed cost
  (``book_returns``): the live allocation on one equity (cash at 0, and at T-bills) and per venue.
* **Schemes.** Fully invested mixes of the same sleeves: the live mix, the Sharpe rule alone (``promoted_weights``) on
  a causal trailing Sharpe (it carries the readings) and on the recorded holdout Sharpes (in-sample here), equal and
  inverse-volatility; compared on Sharpe over T-bills with a paired stationary bootstrap, and the live mix against
  its best sleeve by holdout Sharpe.
* **Independent effects.** The participation ratio of the sleeves' correlation matrix (``participation_ratio``), and
  per book the diversification ratio squared (Choueifaty & Coignard 2008) and Meucci's (2009) effective number of
  bets (``book_effective_n``).
* **Output.** ``results/combined_book.json`` and ``.md`` and one trial row. Report-only: nothing reads it for a verdict.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.data import loaders as data
from lab.research import metrics, registry
from lab.research.discovery import stats

EXPERIMENT = 'combined-book'
STUDY = 'combined_book'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
FILE = f'{STUDY}.json'
SESSIONS_FROM = 'etf-sma-trend'
SPY = 'SPY'
PPY = 252
LOOKBACK = 252
CI = 0.95
PR_CI = 0.90
SEEN = 'seen through its components'


# ---------------------------------------------------------------- the spec

def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    if exp.kind != 'gate_study' or exp.live is not False or exp.holdout[0] != 'none':
        raise SystemExit(f'{EXPERIMENT}: must be a gate_study with live = false and no holdout')
    f = exp.fixed
    return {'sleeves': sorted(exp.universe), 'start': exp.dev[0], 'end': exp.dev[1], 'seed': int(f['seed']),
            'reps': int(f['reps']), 'mean_block': float(f['mean_block']), 'lookback': int(f['lookback']),
            'reweight_every': int(f['reweight_every']), 'comparisons': [c.split(' - ') for c in f['comparisons']]}


# ---------------------------------------------------------------- the pieces (known-answer tested)

def to_sessions(r: pd.Series, sessions: pd.DatetimeIndex) -> pd.Series:
    """Calendar-day returns compounded onto ``sessions``: each session's return is the product of (1 + r) over the days
    after the previous session up to and including it, minus 1. A series already on ``sessions`` is unchanged; days
    after the last session are dropped; a session with no day is 0."""
    r = r.dropna()
    pos = np.searchsorted(sessions.values, r.index.values, side='left')
    keep = pos < len(sessions)
    grown = np.log1p(r[keep]).groupby(sessions[pos[keep]]).sum()
    return np.expm1(grown).reindex(sessions, fill_value=0.0)


def book_returns(r: pd.DataFrame, weights: pd.DataFrame, cash: pd.Series, cost_bps: dict) -> pd.Series:
    """The constant-mix book: each session it holds sleeve i at ``weights`` (rows: sessions), the rest in cash earning
    ``cash`` (a per-session rate), and pays the rebalance from the drifted weights back to the next session's at each
    sleeve's ``cost_bps`` a side (the trades inside a sleeve are already in its return)."""
    w = weights.reindex(index=r.index, columns=r.columns).to_numpy(float)
    x = r.to_numpy(float)
    c = cash.reindex(r.index).fillna(0.0).to_numpy(float)
    gross = (w * x).sum(axis=1) + (1 - w.sum(axis=1)) * c
    drifted = w * (1 + x) / (1 + gross)[:, None]
    nxt = np.vstack([w[1:], w[-1:]])
    bps = np.array([cost_bps[s] for s in r.columns], dtype=float) / 1e4
    cost = (np.abs(nxt - drifted) * bps).sum(axis=1)
    return pd.Series(gross - cost, index=r.index)


def participation_ratio(corr: np.ndarray) -> float:
    """(trace C)^2 / trace(C^2) = K^2 / sum_ij rho_ij^2: K for uncorrelated series, 1 for identical ones."""
    c = np.asarray(corr, dtype=float)
    return float(np.trace(c) ** 2 / np.sum(c * c))


def book_effective_n(w, cov: np.ndarray) -> dict:
    """Two book-level counts of independent bets for weights ``w`` on covariance ``cov``: the diversification ratio
    squared, (sum w_i sigma_i / sigma_p)^2 (Choueifaty & Coignard 2008), and Meucci's (2009) effective number of bets
    on principal components, exp(-sum p_k ln p_k), p_k = (e_k' w)^2 lambda_k / w' cov w."""
    w = np.asarray(w, dtype=float)
    cov = np.asarray(cov, dtype=float)
    var = float(w @ cov @ w)
    if var <= 0:
        return {'dr_squared': None, 'meucci_enb': None}
    dr = float(w @ np.sqrt(np.diag(cov))) / math.sqrt(var)
    lam, vec = np.linalg.eigh(cov)
    p = (vec.T @ w) ** 2 * np.clip(lam, 0, None) / var
    p = p[p > 1e-15]
    return {'dr_squared': dr ** 2, 'meucci_enb': float(math.exp(-(p * np.log(p)).sum()))}


def trailing_scores(r_full: pd.DataFrame, x_full: pd.DataFrame, lookback: int = LOOKBACK) -> dict:
    """Per session, from the ``lookback`` sessions to t-1 only: each sleeve's annualized Sharpe over T-bills (on its
    excess returns ``x_full``) and 1 / sd of its returns; an undefined value, or a zero sd, scores 0."""
    sd = r_full.rolling(lookback).std().shift(1)
    xm, xs = x_full.rolling(lookback).mean().shift(1), x_full.rolling(lookback).std().shift(1)
    return {'trailing_sharpe': (xm / xs.where(xs > 0) * math.sqrt(PPY)).fillna(0.0),
            'inverse_vol': (1 / sd.where(sd > 0)).fillna(0.0)}


def scheduled_weights(score: pd.DataFrame, index: pd.DatetimeIndex, every: int) -> pd.DataFrame:
    """``live.promoted_weights`` of ``score`` (floored at 0, equal when all are 0, at most 70% each) on the first session
    of ``index`` and every ``every`` sessions after, held between."""
    from lab.trading import live

    score = score.reindex(index)
    w = pd.DataFrame(np.nan, index=index, columns=score.columns)
    for t in index[::every]:
        w.loc[t] = live.promoted_weights([float(v) for v in score.loc[t]])
    return w.ffill()


def weight_range(w: pd.DataFrame) -> dict:
    """How far a moving scheme's weights travel: each sleeve's min and max, and the sessions any sleeve held over 50%."""
    return {'min': w.min().round(4).to_dict(), 'max': w.max().round(4).to_dict(),
            'sessions_over_half': int((w > 0.5).any(axis=1).sum())}


def effects_reading(interval) -> str:
    lo, hi = interval
    return 'several' if lo >= 2 else 'about one' if hi < 1.5 else 'between one and two'


def constant(w: dict, index: pd.DatetimeIndex, columns) -> pd.DataFrame:
    return pd.DataFrame([[w.get(c, 0.0) for c in columns]] * len(index), index=index, columns=list(columns))


def ann_sharpe(x: np.ndarray, axis: int = -1) -> np.ndarray:
    sd = x.std(axis=axis, ddof=1)
    return np.where(sd > 0, x.mean(axis=axis) / np.where(sd > 0, sd, 1) * math.sqrt(PPY), 0.0)


def reading(diff: float, lo: float, hi: float) -> str:
    if diff > 0 and lo > 0:
        return 'supported'
    if diff < 0 and hi < 0:
        return 'contradicted'
    return 'not distinguishable'


def bootstrap(sleeves_x: pd.DataFrame, schemes_x: pd.DataFrame, comparisons, cfg: dict, chunk: int = 250) -> dict:
    """Paired stationary bootstrap of whole session rows of [sleeve excess, scheme excess]: a ``PR_CI`` interval for the
    participation ratio, and per comparison (a, b) the Sharpe difference a - b, its ``CI`` interval, the two-sided share
    of resampled differences on the far side of 0 and the reading. Chunked so the PC never holds every path at once."""
    xs, xm = sleeves_x.to_numpy(float), schemes_x.to_numpy(float)
    cols = list(schemes_x.columns)
    t = len(xs)
    rng = np.random.default_rng(cfg['seed'])
    prs, diffs = [], {f'{a} - {b}': [] for a, b in comparisons}
    done = 0
    while done < cfg['reps']:
        n = min(chunk, cfg['reps'] - done)
        idx = stats.stationary_bootstrap_indices(t, t, n, cfg['mean_block'], rng)
        for path in idx:
            c = np.corrcoef(xs[path], rowvar=False)
            prs.append(participation_ratio(c) if np.isfinite(c).all() else math.nan)
        sh = ann_sharpe(xm[idx], axis=1)  # (n, schemes)
        for a, b in comparisons:
            diffs[f'{a} - {b}'].extend(sh[:, cols.index(a)] - sh[:, cols.index(b)])
        done += n
    point = ann_sharpe(xm, axis=0)
    out = {'pr_interval': [float(np.nanquantile(prs, (1 - PR_CI) / 2)), float(np.nanquantile(prs, (1 + PR_CI) / 2))],
           'comparisons': {}}
    for a, b in comparisons:
        d = np.asarray(diffs[f'{a} - {b}'])
        diff = float(point[cols.index(a)] - point[cols.index(b)])
        lo, hi = float(np.quantile(d, (1 - CI) / 2)), float(np.quantile(d, (1 + CI) / 2))
        share = float(min(1.0, 2 * min((d <= 0).mean(), (d >= 0).mean())))  # a percentile summary, not a null p
        out['comparisons'][f'{a} - {b}'] = {'diff': diff, 'interval': [lo, hi], 'share_2sided': share,
                                            'reading': reading(diff, lo, hi)}
    return out


# ---------------------------------------------------------------- the run (pure given its inputs)

def _summary(r: pd.Series, tbill: pd.Series, bench: pd.Series) -> dict:
    s = metrics.summary(r)
    keep = {k: s.get(k) for k in ('start', 'end', 'days', 'cagr', 'vol', 'sharpe', 'max_dd', 't_stat')}
    return keep | {'excess': metrics.excess_summary(r, tbill, bench)}


def _corr_block(x: pd.DataFrame) -> dict:
    c = x.corr().to_numpy()
    lam = np.linalg.eigvalsh(c)[::-1]
    off = c[~np.eye(len(c), dtype=bool)]
    return {'n': len(x), 'matrix': np.round(c, 4).tolist(), 'participation_ratio': participation_ratio(c),
            'eigenvalues': np.round(lam, 4).tolist(), 'pairwise_min': float(off.min()), 'pairwise_max': float(off.max())}


def run(native: dict, sessions: pd.DatetimeIndex, spy: pd.Series, tbill: pd.Series, allocation: dict,
        holdout_sharpes: dict, cost_bps: dict, venues: dict, cfg: dict) -> dict:
    """Everything the study reports, from each sleeve's simulated net returns on its own calendar (``native``), the
    session calendar, SPY's session returns, the T-bill yield, the live allocation (share of equity per sleeve), the
    sleeves' holdout Sharpes, their stressed costs and venues ('alpaca' or the crypto venue)."""
    from lab.trading import live

    names = sorted(native)
    r_full = pd.DataFrame({n: to_sessions(native[n], sessions) for n in names})
    rf_full = -metrics.excess_returns(pd.Series(0.0, index=sessions), tbill).fillna(0.0)  # the session T-bill rate
    x_full = r_full.sub(rf_full, axis=0)
    window = sessions[(sessions >= pd.Timestamp(cfg['start'])) & (sessions <= pd.Timestamp(cfg['end']))]
    r, x, rf = r_full.loc[window], x_full.loc[window], rf_full.loc[window]  # x: sleeve excess
    bench = spy.reindex(window).fillna(0.0)
    zero = pd.Series(0.0, index=window)

    held = {'live': allocation, 'live_tbill': allocation}
    for venue in sorted(set(venues.values())):
        held['alpaca' if venue == 'alpaca' else 'crypto_venue'] = {n: w for n, w in allocation.items()
                                                                   if venues[n] == venue}
    books = {k: book_returns(r, constant(w, window, names), rf if k == 'live_tbill' else zero, cost_bps)
             for k, w in held.items()}

    total = sum(allocation.values())
    fixed = {'live_mix': {n: allocation[n] / total for n in names},
             'holdout_sharpe': dict(zip(names, live.promoted_weights([holdout_sharpes[n] for n in names]))),
             'equal': {n: 1 / len(names) for n in names}}
    weights = {k: constant(v, window, names) for k, v in fixed.items()}
    scores = trailing_scores(r_full, x_full, cfg['lookback'])
    moving = {k: scheduled_weights(v, window, cfg['reweight_every']) for k, v in scores.items()}
    weights |= moving
    schemes = {k: book_returns(r, w, rf, cost_bps) for k, w in weights.items()}
    best = max(names, key=lambda n: holdout_sharpes[n])  # chosen from the recorded looks, before any return here
    schemes_x = pd.DataFrame({k: v - rf for k, v in schemes.items()} | {'best_sleeve': x[best]})

    cov = x.cov().to_numpy()
    down = bench <= bench.quantile(0.10)
    years = {str(y): _corr_block(g) for y, g in x.groupby(x.index.year) if len(g) > 20}
    boot = bootstrap(x, schemes_x, cfg['comparisons'], cfg)
    return {
        'label': SEEN, 'window': [str(window[0].date()), str(window[-1].date())], 'sessions': len(window),
        'allocation': allocation, 'cash_share': 1 - total, 'holdout_sharpes': holdout_sharpes, 'cost_bps': cost_bps,
        'venues': venues,
        'sleeves': {n: _summary(r[n], tbill, bench) for n in names},
        'books': {k: _summary(v, tbill, bench) | {'weights': held[k]}
                  | book_effective_n([held[k].get(n, 0.0) for n in names], cov) for k, v in books.items()},
        # a moving scheme's row shows its mean weights, its DR^2 and ENB are at that mean, and its range is beside it
        'schemes': {k: _summary(v, tbill, bench) | {'weights': weights[k].mean().to_dict()}
                    | book_effective_n(weights[k].mean().to_numpy(), cov)
                    | ({'weight_range': weight_range(weights[k])} if k in moving else {}) for k, v in schemes.items()},
        'correlation': {'sleeves': names, 'full': _corr_block(x), 'spy_lowest_decile': _corr_block(x[down]),
                        'by_year': years, 'pr_interval': boot['pr_interval'],
                        'effects_reading': effects_reading(boot['pr_interval'])},
        'comparisons': boot['comparisons'], 'best_sleeve': best,
    }


def reproduction(native: dict, states: dict, holdout_starts: dict, end: str) -> dict:
    """Each sleeve's simulated stressed return over its recorded holdout window (clipped at ``end``) against the recorded
    stress Sharpe, within ``registry.RESCORE_TOLERANCE``. An integrity check of the simulation, not a look."""
    out = {}
    for n, r in native.items():
        stress = (states[n].get('holdout') or {}).get('stress') or {}
        stop = min(str(stress.get('end') or end), end)
        again = metrics.sharpe(r.loc[holdout_starts[n]:stop].dropna())
        rec = stress.get('sharpe')
        out[n] = {'window': [holdout_starts[n], stop], 'recorded': rec, 'resimulated': round(again, 4),
                  'days': int(r.loc[holdout_starts[n]:stop].dropna().size), 'recorded_days': stress.get('days'),
                  'within_tolerance': rec is not None and abs(again - rec) <= registry.RESCORE_TOLERANCE,
                  'config_is_recorded_look': states[n].get('selected') == (states[n].get('holdout') or {}).get('config')}
    return out


# ---------------------------------------------------------------- output

def _f(v, nd: int = 2) -> str:
    return '—' if v is None else f'{v:.{nd}f}'


def headline(res: dict) -> str:
    c, b, cmp = res['correlation'], res['books'], res['comparisons']
    read = lambda k: f"{_f(cmp[k]['diff'])} ({cmp[k]['reading']})"
    return (f"{SEEN.capitalize()}, {res['window'][0]}..{res['window'][1]}: the {len(c['sleeves'])} live sleeves hold "
            f"{c['full']['participation_ratio']:.1f} independent effects (participation ratio, 90% interval "
            f"{c['pr_interval'][0]:.1f}-{c['pr_interval'][1]:.1f}: {c['effects_reading']}). Sharpe over T-bills, max "
            f"drawdown: Alpaca book {_f(b['alpaca']['excess']['sharpe'])}, {b['alpaca']['max_dd']:.1%}; crypto-venue "
            f"book {_f(b['crypto_venue']['excess']['sharpe'])}, {b['crypto_venue']['max_dd']:.1%}; the rule's one-equity "
            f"book {_f(b['live']['excess']['sharpe'])}, {b['live']['max_dd']:.1%}. Causal Sharpe weights against equal "
            f"{read('trailing_sharpe - equal')} and inverse-vol {read('trailing_sharpe - inverse_vol')}; holdout-Sharpe "
            f"weights (in-sample) against equal {read('holdout_sharpe - equal')}; the live mix against its best sleeve, "
            f"{res['best_sleeve']}, {read('live_mix - best_sleeve')}. Report-only: no weight, verdict, cap or kill "
            "changes.")


def write_markdown(res: dict, path) -> None:
    names = res['correlation']['sleeves']
    lines = [f'# Combined-book backtest (E3, #2798), {SEEN}', '', f"**{res['summary']['verdict_reason']}**", '',
             f"{res['sessions']} NYSE sessions {res['window'][0]}..{res['window'][1]}; each sleeve re-simulated at its "
             'recorded selected config and stressed cost on prices cut at 2026-09-24; crypto days compounded onto '
             'sessions; Sharpe over T-bills (^IRX). Every session was already seen by a look or study of each sleeve, so '
             'this is not holdout evidence.', '', '## Books', '',
             '| book | CAGR | vol | Sharpe | Sharpe over T-bills | t | max DD | beta to SPY | DR^2 | Meucci ENB |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for k, b in [*res['books'].items(), *((f'scheme: {k}', v) for k, v in res['schemes'].items()),
                 *((f'sleeve: {k}', v) for k, v in res['sleeves'].items())]:
        e = b['excess']
        lines.append(f"| {k} | {b['cagr']:.1%} | {b['vol']:.1%} | {_f(b['sharpe'])} | {_f(e['sharpe'])} | "
                     f"{_f(e['t_stat'])} | {b['max_dd']:.1%} | {_f(e.get('beta'))} | {_f(b.get('dr_squared'))} | "
                     f"{_f(b.get('meucci_enb'))} |")
    lines += ['', '## Weights (trailing_sharpe and inverse_vol: mean over the window, range in the json)', '',
              '| sleeve | live allocation | ' + ' | '.join(res['schemes']) + ' |',
              '|---|---:|' + '---:|' * len(res['schemes'])]
    for n in names:
        cells = [_f(v['weights'][n]) for v in res['schemes'].values()]
        lines.append(f"| {n} | {_f(res['allocation'][n])} | " + ' | '.join(cells) + ' |')
    lines.append(f"| cash | {_f(res['cash_share'])} | " + ' | '.join('0.00' for _ in res['schemes']) + ' |')
    lines += ['', '## Correlation of excess returns', '', '| | ' + ' | '.join(names) + ' |',
              '|---|' + '---:|' * len(names)]
    full = res['correlation']['full']
    lines += [f'| {n} | ' + ' | '.join(f'{v:.2f}' for v in row) + ' |' for n, row in zip(names, full['matrix'])]
    down = res['correlation']['spy_lowest_decile']
    lines += ['', f"Participation ratio {full['participation_ratio']:.2f} (eigenvalues {full['eigenvalues']}); on the "
              f"{down['n']} sessions in SPY's lowest decile {down['participation_ratio']:.2f}, pairwise "
              f"{down['pairwise_min']:.2f} to {down['pairwise_max']:.2f}.", '',
              '| year | sessions | participation ratio | pairwise min | pairwise max |', '|---|---:|---:|---:|---:|']
    lines += [f"| {y} | {b['n']} | {b['participation_ratio']:.2f} | {b['pairwise_min']:.2f} | {b['pairwise_max']:.2f} |"
              for y, b in res['correlation']['by_year'].items()]
    lines += ['', '## Weightings compared (holdout_sharpe rows are in-sample: only "contradicted" informs)', '',
              '| comparison | Sharpe difference | 95% interval | two-sided share | reading |', '|---|---:|---|---:|---|']
    lines += [f"| {k} | {_f(v['diff'])} | {_f(v['interval'][0])} to {_f(v['interval'][1])} | {_f(v['share_2sided'], 3)} | "
              f"{v['reading']} |" for k, v in res['comparisons'].items()]
    lines += ['', '## Reproduction of the recorded holdout Sharpes (integrity check, not a look)', '',
              '| sleeve | window | recorded | re-simulated | days (recorded) | within 0.02 |', '|---|---|---:|---:|---|---|']
    lines += [f"| {n} | {v['window'][0]}..{v['window'][1]} | {_f(v['recorded'], 3)} | {_f(v['resimulated'], 3)} | "
              f"{v['days']} ({v['recorded_days']}) | {'yes' if v['within_tolerance'] else '**no**'} |"
              for n, v in res['reproduction'].items()]
    lines += ['', '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


CAVEATS = [
    'Seen through its components: every session of the window was in a recorded look or study of each sleeve; this '
    'measures the book, it is not out-of-sample evidence for it.',
    'Today\'s allocation is held over the whole window; the live book had other sleeves and weights in the past.',
    'The one-equity book rebalances across venues each session, which two separate accounts (Alpaca, the crypto venue) '
    'cannot; the per-venue books show each account on its own.',
    'Cash earns 0 in the primary book (paper cash, BIL wound down); live_tbill shows the book with cash at T-bills.',
    'Four sleeves and about seven years: a Sharpe difference between weightings needs to be large to be told apart.',
    'The holdout_sharpe weights are in-sample: three of their four inputs (etf-sma-trend 2018 on, crypto-trend 2022 on, '
    'crypto-trend-basket 2023 on) were measured inside this window, so only a "contradicted" reading there informs; the '
    'trailing_sharpe rows carry the reading. live.holdout_sharpe is over T-bills where the look carries it and raw '
    'otherwise (holdout_sharpe_basis).',
    'Not a path to live weights on its own: etf-sma-trend and both crypto sleeves are INCUBATE, held at a labelled 10% '
    '(AGENTS.md); Sharpe weights on them would need the owner as well as a risk-reviewed PR.',
    'The four-sleeve book leaves out the treasury buffer, the AI-ideas, ai-ratings and tokenized-gap sleeves, and the '
    "crypto venue's idle cash (80% of its equity at today's allocations).",
    'Crypto days end at 00:00 UTC, three to four hours after the NYSE close, so part of a crypto move lands one session '
    'later than the ETF move it answers: the ETF-crypto correlation is slightly understated and the effective number '
    'slightly overstated.',
    "crypto-trend-basket trades today's coin list over the whole window (survivorship inherited from its experiment).",
    "A session before a sleeve's data starts counts as a 0 return; every sleeve has history before 2019-10-01.",
    'The lowest-decile correlation is conditional on a tail and biased toward zero under normality (Boyer, Gibson & '
    'Loretan 1999); read it beside the full-window matrix, not alone.',
]


def account(exp) -> str:
    """The account whose equity a sleeve's allocation multiplies: the crypto session sizes every crypto sleeve on the
    crypto venue's equity (ADR 0010), the equity sessions every other on Alpaca's. Not ``live.sleeve_venue``, which
    reads ``CRYPTO_VENUE`` from this process's environment (unset on the PC, so 'alpaca')."""
    from lab.trading import live

    return 'crypto_venue' if live.is_crypto(exp) else 'alpaca'


def main(argv=None) -> None:
    argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}').parse_args(argv)
    from lab.research import cash_hurdle
    from lab.trading import live

    cfg = spec()
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    book = live.passing()
    if sorted(e.name for e in book) != cfg['sleeves']:
        raise SystemExit(f"{EXPERIMENT}: live.passing() is {sorted(e.name for e in book)}, the pre-registered sleeves "
                         f"are {cfg['sleeves']}; not run")
    tbill = cash_hurdle.tbill()
    native, states, starts, loaded, venues = {}, {}, {}, {'tbill': tbill}, {}
    for e in book:
        exp, state = registry.Experiment.load(e.name), registry.load_state(e.name)
        prices = {k: v.loc[:cfg['end']].copy() for k, v in exp.prices().items()}
        native[e.name] = registry.simulate(exp, prices, {**exp.fixed, **state['selected']}, exp.stress_cost_bps).net
        states[e.name], starts[e.name], loaded[e.name] = state, exp.holdout[0], prices
        venues[e.name] = account(e)
        if exp.strategy in live.FRED_SIGNALS:  # a FRED series the strategy reads itself (the committed snapshot)
            series = {**exp.fixed, **state['selected']}['series']
            loaded[f'fred/{series}'] = data.fred(series)
        if e.name == SESSIONS_FROM:
            sessions = native[e.name].index
            spy = prices['close'][SPY].pct_change()
    res = run(native, sessions, spy, tbill, {e.name: e.allocation for e in book},
              {e.name: live.holdout_sharpe(e.name) for e in book},
              {e.name: registry.Experiment.load(e.name).stress_cost_bps for e in book}, venues, cfg)
    res['reproduction'] = reproduction(native, states, starts, cfg['end'])
    res['allocation_view'] = live.allocation_view(book)
    res['holdout_sharpe_basis'] = {n: 'over T-bills' if ((s.get('holdout') or {}).get('stress') or {}).get('excess')
                                   else 'raw' for n, s in states.items()}
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'run_at': at, 'kind': 'gate_study', 'verdict': 'diagnostic',
           'data_version': data.DATA_VERSION, 'spec': cfg, **res, 'caveats': CAVEATS}
    res['summary'] = {'verdict_reason': headline(res)}  # the board's study_row reads summary.verdict_reason
    registry.append_trials([{
        'experiment': EXPERIMENT, 'at': at, 'kind': 'gate_study',
        'config': {'window': res['window'], 'seed': cfg['seed'], 'reps': cfg['reps'], 'mean_block': cfg['mean_block'],
                   'lookback': cfg['lookback'], 'reweight_every': cfg['reweight_every']},
        'sleeves': cfg['sleeves'], 'live_sharpe_excess': res['books']['live']['excess']['sharpe'],
        'participation_ratio': res['correlation']['full']['participation_ratio'],
        'effects_reading': res['correlation']['effects_reading'],
        'comparisons': {k: v['reading'] for k, v in res['comparisons'].items()}, 'sr_per_period': None}],
        registry.input_fingerprint(loaded, through=cfg['end']), provenance, path=TRIALS)
    (RESULTS / FILE).write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])


if __name__ == '__main__':
    main()

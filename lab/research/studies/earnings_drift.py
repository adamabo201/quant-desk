"""Do large US stocks keep drifting after a large reaction to their earnings?

    python -m lab.research.studies.earnings_drift              # development window only (appends the 8 trials)
    python -m lab.research.studies.earnings_drift --holdout    # the one holdout look of the dev-selected rule
                                                      # (refused below the develop bar; refused once done)

Experiment ``lab/experiments/earnings-drift-large-caps.toml`` (pre-registered 2026-11-04): the event, the entry at the
close after the reaction session, costs and both bars are stated there. Data: ``lab.research.studies.earnings_drift_data``.
Research only: no order path, and a PASS still needs a forward shadow and the owner's go.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import earnings_drift_data as edd

EXPERIMENT = 'earnings-drift-large-caps'
STUDY = 'earnings_drift'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CLOSE_HOUR = 16
DEVELOP_T, DEVELOP_SHARPE = 2.5, 0.5
HOLDOUT_SHARPE, HOLDOUT_T, HOLDOUT_DRAWDOWN = 0.6, 2.0, -0.35
YEAR = 252


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'grid': dict(exp.grid), 'min_events': int(f['min_events']),
            'cost': (float(f['cost_bps_per_side']) + float(f['hedge_cost_bps_per_side'])) / 1e4, 'borrow': float(f['short_borrow_annual'])}


def reaction_index(accepted: pd.Timestamp, days: pd.DatetimeIndex) -> int | None:
    """The position in ``days`` of the session reacting to a release at New York time ``accepted``: that day if before
    the close, else the next session; a later session when that day did not trade. None past the end."""
    day = accepted.normalize()
    if accepted.hour >= CLOSE_HOUR:
        day += pd.Timedelta(days=1)
    i = days.searchsorted(day)
    return int(i) if i < len(days) else None


def reactions(accepted, closes: pd.Series, spy: pd.Series, is_member) -> list[dict]:
    """``{i, reaction}`` per event, ``i`` being the reaction session's position on SPY's calendar. A name not trading on
    the session or the one before is left out, as is one outside the index on the day."""
    days = spy.index
    out = []
    aligned = closes.reindex(days)
    for t in accepted:
        i = reaction_index(t, days)
        if i is None or i < 1 or not is_member(days[i]):
            continue
        a, b = aligned.iloc[i - 1], aligned.iloc[i]
        if pd.notna(a) and pd.notna(b) and a > 0:
            out.append({'i': i, 'reaction': float(b / a - 1) - float(spy.iloc[i] / spy.iloc[i - 1] - 1)})
    return out


def position_path(closes: np.ndarray, spy: np.ndarray, i: int, hold: int, side: int, cost: float, borrow: float,
                  entry_at: str = 'reaction_next_close') -> tuple[int, np.ndarray] | None:
    """(first day of return, net excess return per day) from the close of session ``i`` (if entry_at=='reaction_close')
    or ``i + 1`` (if entry_at=='reaction_next_close'); None without a close to enter on. Stops at the last close if the
    name stops trading. Costs fall on the first and last day."""
    entry = i if entry_at == 'reaction_close' else i + 1
    if entry >= len(closes) or not np.isfinite(closes[entry]):
        return None
    last = min(entry + hold, len(closes) - 1)
    window = closes[entry:last + 1]
    stop = np.where(~np.isfinite(window))[0]
    if len(stop):
        window = window[:stop[0]]
    if len(window) < 2:
        return None
    n = len(window) - 1
    rets = window[1:] / window[:-1] - 1
    bench = spy[entry + 1:entry + n + 1] / spy[entry:entry + n] - 1
    net = side * (rets - bench)
    net[0] -= cost
    net[-1] -= cost
    if side < 0:
        net -= borrow / YEAR
    return entry + 1, net


def portfolio(events: list[dict], paths: dict[str, np.ndarray], spy: np.ndarray, threshold: float, hold: int, sides: str,
              cost: float, borrow: float, entry_at: str = 'reaction_next_close') -> tuple[np.ndarray, int]:
    """Daily return of the equal-weight portfolio on SPY's calendar, and how many positions it took."""
    total, count = np.zeros(len(spy)), np.zeros(len(spy))
    n = 0
    for e in events:
        if abs(e['reaction']) < threshold or (e['reaction'] < 0 and sides == 'long'):
            continue
        got = position_path(paths[e['ticker']], spy, e['i'], hold, 1 if e['reaction'] > 0 else -1, cost, borrow, entry_at=entry_at)
        if got is None:
            continue
        start, net = got
        total[start:start + len(net)] += net
        count[start:start + len(net)] += 1
        n += 1
    return np.divide(total, count, out=np.zeros(len(spy)), where=count > 0), n


def stats(returns: pd.Series, events: int) -> dict:
    if not len(returns) or returns.std() == 0:
        return {'events': events, 'sharpe': None, 't_monthly': None, 'annual_pct': None, 'max_drawdown': None}
    monthly = (1 + returns).groupby(returns.index.to_period('M')).prod() - 1
    t = float(monthly.mean() / monthly.std() * np.sqrt(len(monthly))) if len(monthly) > 1 and monthly.std() > 0 else None
    equity = (1 + returns).cumprod()
    years = len(returns) / YEAR
    return {'events': events, 'sharpe': round(float(returns.mean() / returns.std() * np.sqrt(YEAR)), 3), 't_monthly': round(t, 3) if t is not None else None,
            'annual_pct': round(float(equity.iloc[-1] ** (1 / years) - 1) * 100, 2), 'max_drawdown': round(float((equity / equity.cummax() - 1).min()), 3)}


def select(grid: list[dict], min_events: int) -> dict | None:
    able = [g for g in grid if g['events'] >= min_events and g['sharpe'] is not None]
    return max(able, key=lambda g: g['sharpe']) if able else None


def clears_develop(sel: dict | None) -> bool:
    return bool(sel and (sel['t_monthly'] or 0) >= DEVELOP_T and sel['sharpe'] >= DEVELOP_SHARPE)


def verdict(hold: dict, min_events: int) -> tuple[str, str]:
    if hold['events'] < min_events:
        return 'inconclusive', f"Only {hold['events']} holdout events (needs {min_events})."
    if (hold['sharpe'] or 0) >= HOLDOUT_SHARPE and (hold['t_monthly'] or 0) >= HOLDOUT_T and (hold['max_drawdown'] or -1) > HOLDOUT_DRAWDOWN:
        return 'edge', f"Holdout Sharpe {hold['sharpe']}, monthly t {hold['t_monthly']}, drawdown {hold['max_drawdown']} clear the bar after stressed costs."
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after stressed costs.'


# ---------------------------------------------------------------- data

def load(end: str) -> tuple[list[dict], dict[str, np.ndarray], pd.Series, dict]:
    """Every event's reaction, each name's closes on SPY's calendar, SPY, and how the sample was built."""
    last = pd.Timestamp(end)
    rows, _ = edd.membership()
    uni = edd.build_universe(last)
    spy_bars = edd.alpaca_bars('SPY', str(last.date()), end=str(last.date()))
    spy = spy_bars['close'].copy()
    spy.index = pd.DatetimeIndex(spy.index).tz_localize(None).normalize()
    spy = spy[~spy.index.duplicated(keep='last')]
    events, paths, skipped = [], {}, {'no_cik': 0, 'no_bars': 0}
    for ticker, u in uni['tickers'].items():
        if not u.get('cik'):
            skipped['no_cik'] += 1
            continue
        try:
            bars = edd.alpaca_bars(ticker, u['asof'])
            sub = edd.submissions(int(u['cik']))
        except Exception:  # noqa: BLE001 - one name failing is counted, never guessed
            skipped['no_bars'] += 1
            continue
        if bars is None or not len(bars):
            skipped['no_bars'] += 1
            continue
        closes = bars['close'].copy()
        closes.index = pd.DatetimeIndex(closes.index).tz_localize(None).normalize()
        closes = closes[~closes.index.duplicated(keep='last')]
        spans = [(pd.Timestamp(a), pd.Timestamp(b) if b else last + pd.Timedelta(days=1)) for a, b in u['spans']]
        member = lambda d, s=spans: any(a <= d < b for a, b in s)
        for e in reactions(edd.earnings_events(sub)['accepted'], closes, spy, member):
            events.append({**e, 'ticker': ticker})
        paths[ticker] = closes.reindex(spy.index).to_numpy(dtype=float)
    return events, paths, spy, {'tickers': len(uni['tickers']), 'events': len(events), 'skipped': skipped, 'members_sha256': uni.get('members_sha256')}


def window_returns(daily: np.ndarray, spy: pd.Series, window) -> pd.Series:
    s = pd.Series(daily, index=spy.index)
    return s[(s.index >= pd.Timestamp(window[0])) & (s.index <= pd.Timestamp(window[1]))]


def in_window(events: list[dict], spy: pd.Series, window) -> list[dict]:
    lo, hi = pd.Timestamp(window[0]), pd.Timestamp(window[1])
    return [e for e in events if lo <= spy.index[e['i']] <= hi]


# ---------------------------------------------------------------- run

def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    events, paths, spy, sample = load(cfg['dev'][1])
    dev = in_window(events, spy, cfg['dev'])
    spy_a = spy.to_numpy(dtype=float)
    g, grid = cfg['grid'], []
    for threshold in g['threshold_pct']:
        for hold in g['hold']:
            for sides in g['sides']:
                daily, n = portfolio(dev, paths, spy_a, threshold / 100, hold, sides, cfg['cost'], cfg['borrow'])
                grid.append({'threshold_pct': threshold, 'hold': hold, 'sides': sides, **stats(window_returns(daily, spy, cfg['dev']), n)})
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'equity_study', 'config': {k: r[k] for k in ('threshold_pct', 'hold', 'sides')},
                             'start': cfg['dev'][0], 'end': cfg['dev'][1], 'events': r['events'], 'sharpe': r['sharpe'], 't_stat': r['t_monthly'],
                             'annual_pct': r['annual_pct'], 'max_drawdown': r['max_drawdown']} for r in grid],
                           registry.input_fingerprint({'events': events, 'paths': paths, 'spy': spy, 'sample': sample}),
                           provenance, path=TRIALS)
    sel = select(grid, cfg['min_events'])
    cleared = clears_develop(sel)
    why = (f"Dev-selected: reaction >= {sel['threshold_pct']}%, hold {sel['hold']}, {sel['sides']}: {sel['events']} events, Sharpe {sel['sharpe']}, monthly t {sel['t_monthly']}, "
           f"{sel['annual_pct']}%/yr over SPY, drawdown {sel['max_drawdown']}. " if sel else 'No rule reached the minimum events. ')
    why += 'Clears the develop bar; one holdout look is allowed.' if cleared else f'Below the develop bar (t >= {DEVELOP_T:g}, Sharpe >= {DEVELOP_SHARPE:g}): the holdout is not looked at.'
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample}, 'rules': {'grid': grid, 'selected': sel, 'cleared_develop_bar': cleared},
           'summary': {'verdict_reason': why}, 'holdout': None}
    if not cleared:
        res['verdict'] = 'no edge'
    return res


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    sel = (res.get('rules') or {}).get('selected')
    if not sel or not res['rules'].get('cleared_develop_bar'):
        raise SystemExit(f'{EXPERIMENT}: below the develop bar; the holdout is never looked at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; re-running needs --force and is recorded as contaminated")
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    events, paths, spy, sample = load(cfg['holdout'][1])
    daily, n = portfolio(in_window(events, spy, cfg['holdout']), paths, spy.to_numpy(dtype=float), sel['threshold_pct'] / 100, sel['hold'], sel['sides'], cfg['cost'], cfg['borrow'])
    hold = stats(window_returns(daily, spy, cfg['holdout']), n)
    v, why = verdict(hold, cfg['min_events'])
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def write_markdown(res: dict, path) -> None:
    lines = [f'# {EXPERIMENT}', '', res['summary']['verdict_reason'], '', f"Sample: {res['sample']['dev']}", '',
             '| reaction % | hold | sides | events | Sharpe | t | %/yr over SPY | drawdown |', '|---|---|---|---|---|---|---|---|']
    for g in res['rules']['grid']:
        lines.append(f"| {g['threshold_pct']} | {g['hold']} | {g['sides']} | {g['events']} | {g['sharpe']} | {g['t_monthly']} | {g['annual_pct']} | {g['max_drawdown']} |")
    if res.get('holdout'):
        lines += ['', f"Holdout ({res['holdout']['at']}): {res['holdout']['selected']}; verdict {res.get('verdict')}."]
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.earnings_drift')
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule')
    ap.add_argument('--force', action='store_true', help='re-run a holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    path = RESULTS / f'{STUDY}.json'
    if args.holdout:
        res = holdout(json.loads(path.read_text()), cfg, args.force)
    else:
        prev = json.loads(path.read_text()) if path.exists() else {}
        if prev.get('holdout'):
            raise SystemExit(f'{EXPERIMENT}: the holdout was already evaluated; a new dev run would re-select after it')
        res = develop(cfg)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])


if __name__ == '__main__':
    main()

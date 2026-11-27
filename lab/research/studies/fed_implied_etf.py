"""Does a shift in the Fed move Kalshi implies predict TLT or SPY? The contract is the signal; the ETF is the trade.

    python -m lab.research.studies.fed_implied_etf              # development window only (appends the 24 trials)
    python -m lab.research.studies.fed_implied_etf --holdout    # the one holdout look of the dev-selected rule
                                                       # (refused below the develop bar; refused once done)

Experiment ``lab/experiments/fed-implied-etf.toml`` (pre-registered 2026-11-03): the signal, the rules, the entry at the
close after the signal and both bars are stated there. Reads Kalshi's public market data and ``lab.data.loaders`` bars. No order
of any kind; a PASS still needs a forward shadow and the owner's go.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.predmarkets import kalshi
from lab.research.studies.kalshi_maker import wcluster_t

EXPERIMENT = 'fed-implied-etf'
STUDY = 'fed_implied_etf'
SERIES = 'KXFEDDECISION'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
MOVES = {'H0': 0, 'C25': -25, 'C26': -50, 'C>25': -50, 'H25': 25, 'H26': 50, 'H>25': 50}  # older tickers write 'more than 25' as >25
CLOSE_UTC_HOUR = 20      # at or before the 16:00 ET close in summer and winter
HISTORY_DAYS = 120       # how long before a meeting its markets are read
DAY = 86400
DEVELOP_T = 2.5
HOLDOUT_T = 2.0
CASH_SPREAD = 0.02


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'grid': dict(exp.grid), 'cost': float(exp.fixed['cost_bps_per_side']) / 1e4,
            'borrow': float(exp.fixed['short_borrow_annual']), 'min_trades': int(exp.fixed['min_trades']), 'min_meetings': int(exp.fixed['min_meetings'])}


def move_of(ticker: str) -> int | None:
    """The move one market pays on, from its ticker's last part (``KXFEDDECISION-25SEP-C25``), or None."""
    m = re.search(r'-([HC]>?\d+)$', str(ticker))
    return MOVES.get(m[1]) if m else None


def meeting_of(ticker: str) -> str:
    return str(ticker).rsplit('-', 1)[0]


def price_of(candle: dict) -> float | None:
    bid, ask, last = candle.get('bid'), candle.get('ask'), candle.get('last')
    if bid is not None and ask is not None and ask >= bid:
        return (bid + ask) / 2
    return last


def expected_moves(candles: dict[str, list[dict]], sessions: list[pd.Timestamp]) -> pd.Series:
    """One meeting's expected move in bp per session, from the standing quote at the cut. A session where no market had
    yet quoted is left out. A market with no recognised move stops the meeting's reading, never a guess."""
    if not candles or any(move_of(t) is None for t in candles):
        return pd.Series(dtype=float)
    out = {}
    for day in sessions:
        cut = int(day.replace(hour=CLOSE_UTC_HOUR, tzinfo=timezone.utc).timestamp())
        total, weight = 0.0, 0.0
        for ticker, rows in candles.items():
            before = [c for c in rows if c['t'] <= cut]
            p = price_of(before[-1]) if before else None
            if p is not None and p >= 0:
                total += p * move_of(ticker)
                weight += p
        if weight > 0:
            out[day] = total / weight
    return pd.Series(out, dtype=float)


def signals(meetings: dict[str, pd.Series], lookback: int, threshold: float, sessions: list[pd.Timestamp], ends: dict[str, pd.Timestamp]) -> list[dict]:
    """``{day, side, meeting, shift}`` per session: each session reads the next meeting after it, and a shift is measured
    within one meeting, so a roll to the next meeting is never a signal."""
    order = sorted(ends, key=lambda m: ends[m])
    out = []
    for i, day in enumerate(sessions):
        meeting = next((m for m in order if ends[m] > day), None)
        if meeting is None or i < lookback or meeting not in meetings:
            continue
        s = meetings[meeting]
        was = sessions[i - lookback]
        if day in s.index and was in s.index:
            shift = float(s[day] - s[was])
            if abs(shift) >= threshold:
                out.append({'day': day, 'side': 1 if shift < 0 else -1, 'meeting': meeting, 'shift': round(shift, 3)})
    return out


def trades(sig: list[dict], closes: pd.Series, hold: int, cost: float, borrow: float, entry: str = 'next_close') -> list[dict]:
    """Enter at the decision session close (entry='decision_close' or 'close') or the session after
    (entry='next_close'), exit ``hold`` sessions on, one trade at a time."""
    days = list(closes.index)
    where = {d: i for i, d in enumerate(days)}
    out, free_from = [], 0
    for s in sig:
        i = where.get(s['day'])
        if i is None:
            continue
        a = i if entry in ('decision_close', 'close') else i + 1
        b = a + hold
        if a < free_from or b >= len(days):
            continue
        gross = s['side'] * (float(closes.iloc[b]) / float(closes.iloc[a]) - 1)
        carry = borrow * hold / 252 if s['side'] < 0 else 0.0
        out.append({'signal': s['day'], 'entry': days[a], 'exit': days[b], 'side': s['side'], 'meeting': s['meeting'], 'net': gross - 2 * cost - carry})
        free_from = b
    return out


def stats(rows: list[dict]) -> dict:
    if not rows:
        return {'trades': 0, 'meetings': 0, 'mean_net_bps': None, 't_meeting': None, 'hit_rate': None, 'total_net_pct': None}
    x = np.array([r['net'] for r in rows], float)
    clusters = [r['meeting'] for r in rows]
    t = wcluster_t(x, np.ones(len(x)), clusters) if len(set(clusters)) > 1 else None
    return {'trades': len(rows), 'meetings': len(set(clusters)), 'mean_net_bps': round(float(x.mean()) * 1e4, 2),
            't_meeting': round(float(t), 3) if t is not None and np.isfinite(t) else None,
            'hit_rate': round(float((x > 0).mean()), 3), 'total_net_pct': round(float(np.prod(1 + x) - 1) * 100, 3)}


def select(grid: list[dict], min_trades: int, min_meetings: int) -> dict | None:
    able = [g for g in grid if g['trades'] >= min_trades and g['meetings'] >= min_meetings and g['t_meeting'] is not None]
    return max(able, key=lambda g: g['t_meeting']) if able else None


def verdict(hold: dict, years: float, tbill: float | None, min_trades: int) -> tuple[str, str]:
    if hold['trades'] < min_trades:
        return 'inconclusive', f"The selected rule traded only {hold['trades']} times on the holdout (needs {min_trades})."
    annual = (1 + hold['total_net_pct'] / 100) ** (1 / years) - 1 if years > 0 else None
    hurdle = None if tbill is None else tbill + CASH_SPREAD
    if hold['mean_net_bps'] > 0 and (hold['t_meeting'] or 0) >= HOLDOUT_T and annual is not None and hurdle is not None and annual >= hurdle:
        return 'edge', f'Holdout net {annual:.1%}/yr, above T-bills + 2% ({hurdle:.1%}), with meeting-clustered t >= {HOLDOUT_T:g}.'
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after stressed costs.'


# ---------------------------------------------------------------- data

def load(window: tuple[str, str], tickers: list[str]) -> tuple[dict, dict, dict, list[pd.Timestamp]]:
    """(expected move per meeting, each meeting's end, closes per ETF, the window's sessions)."""
    from lab.data import loaders as data
    start, end = pd.Timestamp(window[0]), pd.Timestamp(window[1])
    lo, hi = int(start.tz_localize('UTC').timestamp()), int((end + pd.Timedelta(days=HISTORY_DAYS)).tz_localize('UTC').timestamp())
    markets = kalshi.settled_markets(SERIES, lo, hi)
    groups: dict[str, list[dict]] = {}
    for m in markets:
        groups.setdefault(meeting_of(m['ticker']), []).append(m)
    closes = {t: data.bars(t)['close'] for t in tickers}
    for t, s in closes.items():
        s.index = pd.DatetimeIndex(s.index).tz_localize(None).normalize()
        closes[t] = s[~s.index.duplicated(keep='last')]
    sessions = [d for d in closes[tickers[0]].index if start <= d <= end]
    ends = {k: pd.Timestamp(max(m['close_time'] for m in ms)).tz_localize(None).normalize() for k, ms in groups.items()}
    meetings = {}
    for k, ms in groups.items():
        close_ts = int(ends[k].tz_localize('UTC').timestamp()) + DAY
        got = kalshi.candles(f'{STUDY}_{k}', [m['ticker'] for m in ms], close_ts - HISTORY_DAYS * DAY, close_ts, period=60)
        meetings[k] = expected_moves(got, [d for d in sessions if d < ends[k]])
    return meetings, ends, closes, sessions


def run_rule(meetings, ends, closes, sessions, cfg, target, lookback, threshold, hold) -> list[dict]:
    sig = signals(meetings, lookback, threshold, sessions, ends)
    entry = cfg.get('entry', 'next_close')
    return trades(sig, closes[target], hold, cfg['cost'], cfg['borrow'], entry=entry)


# ---------------------------------------------------------------- run

def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    g = cfg['grid']
    meetings, ends, closes, sessions = load(tuple(cfg['dev']), list(g['target']))
    grid = []
    for target in g['target']:
        for lookback in g['lookback']:
            for threshold in g['threshold_bp']:
                for hold in g['hold']:
                    config = {'target': target, 'lookback': lookback, 'threshold_bp': threshold, 'hold': hold}
                    grid.append({**config, **stats(run_rule(meetings, ends, closes, sessions, cfg, target, lookback, threshold, hold))})
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study', 'config': {k: r[k] for k in ('target', 'lookback', 'threshold_bp', 'hold')},
                             'start': cfg['dev'][0], 'end': cfg['dev'][1], 'trades': r['trades'], 'events': r['meetings'], 'mean_pnl': r['mean_net_bps'],
                             't_stat': r['t_meeting'], 'hit_rate': r['hit_rate']} for r in grid],
                           registry.input_fingerprint({'meetings': meetings, 'ends': ends, 'closes': closes,
                                                       'sessions': sessions}), provenance, path=TRIALS)
    sel = select(grid, cfg['min_trades'], cfg['min_meetings'])
    cleared = bool(sel and sel['t_meeting'] >= DEVELOP_T)
    why = (f"Dev-selected: {sel['target']}, {sel['lookback']}-session shift of {sel['threshold_bp']}bp, hold {sel['hold']}: {sel['trades']} trades, "
           f"{sel['mean_net_bps']:+.1f}bp each, t {sel['t_meeting']:.2f}. " if sel else 'No rule reached the minimum trades and meetings. ')
    why += 'Clears the develop bar; one holdout look is allowed.' if cleared else f'Below the develop bar (t >= {DEVELOP_T:g}): the holdout is not looked at.'
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': {'meetings': len(meetings), 'sessions': len(sessions)}},
           'rules': {'grid': grid, 'selected': sel, 'cleared_develop_bar': cleared}, 'summary': {'verdict_reason': why}, 'holdout': None}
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
    meetings, ends, closes, sessions = load(tuple(cfg['holdout']), [sel['target']])
    hold = stats(run_rule(meetings, ends, closes, sessions, cfg, sel['target'], sel['lookback'], sel['threshold_bp'], sel['hold']))
    years = (pd.Timestamp(cfg['holdout'][1]) - pd.Timestamp(cfg['holdout'][0])).days / 365.25
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, years, tbill, cfg['min_trades'])
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'tbill': tbill, 'looks': len(res.get('previous_holdouts') or []) + 1}
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def write_markdown(res: dict, path) -> None:
    lines = [f'# {EXPERIMENT}', '', res['summary']['verdict_reason'], '', '| target | lookback | bp | hold | trades | meetings | net bp | t | hit |', '|---|---|---|---|---|---|---|---|---|']
    for g in res['rules']['grid']:
        lines.append(f"| {g['target']} | {g['lookback']} | {g['threshold_bp']} | {g['hold']} | {g['trades']} | {g['meetings']} | {g['mean_net_bps']} | {g['t_meeting']} | {g['hit_rate']} |")
    if res.get('holdout'):
        lines += ['', f"Holdout ({res['holdout']['at']}): {res['holdout']['selected']}; verdict {res.get('verdict')}."]
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.fed_implied_etf')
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

"""The maker side of Kalshi game fills that print away from Polymarket (Rothschild & Sethi 2016).

    python -m lab.research.studies.kalshi_poly_gap              # development window only (appends the 3 trials)
    python -m lab.research.studies.kalshi_poly_gap --holdout    # the one holdout look of the dev-selected rule
                                                       # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/kalshi-polymarket-gap-fade.toml`` (pre-registered 2026-10-23).

* Games: exactly ``lab.research.studies.kalshi_polymarket.build_sample`` (same seed and per-league cap), split by ET game date.
* Kalshi: every fill on both game markets from start - 24h to start - 10 min (``/historical/trades`` or
  ``/markets/trades`` by ticker). Polymarket: the minute price history of the outcome token mapped to the first Kalshi
  market (the other side is 1 - p); the reference is the latest point at or before the fill, at most 10 min old.
* gap = taker price - Polymarket price of the side the taker bought. Maker side = opposite the taker. P&L per
  contract = payoff - maker price - stressed maker fee - 1c haircut; weight min(count, 100); taker price in [0.03, 0.97].
* Rules: gap >= {0.02, 0.04, 0.06}; every rule is a trial; the dev-selected rule (highest game-clustered t with
  >= 300 fills and >= 50 games) gets one holdout look.
* Bar: holdout net > 0, >= 50 games, game- and date-clustered t >= 2, and annualized return on locked capital
  >= the mean 13-week T-bill over the holdout + 2%/yr.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.predmarkets import kalshi
from lab.predmarkets import event_match as em
from lab.research.studies import kalshi_polymarket as kp
from lab.research.studies.kalshi_maker import maker_fee, wcluster_t

EXPERIMENT = 'kalshi-polymarket-gap-fade'
STUDY = 'kalshi_poly_gap'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = kp.CACHE.parent / 'kalshi_poly_gap'
PRE_START_S = 24 * 3600
END_BEFORE_S = 600
CASH_SPREAD = 0.02
DAY = 86400


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'gaps': list(exp.grid['min_gap']),
            'poly_max_age': int(f['poly_max_age_seconds']), 'haircut': float(f['haircut']),
            'band': tuple(f['price_band']), 'min_fills': int(f['min_fills']), 'min_events': int(f['min_events'])}


# ---------------------------------------------------------------- data

def kalshi_fills(ticker: str, start: int, end: int, cutoff: int) -> list[dict]:
    path = CACHE / 'kalshi_fills' / f'{ticker}_{start}_{end}.json'
    cached = kalshi._read_cache(path)
    if cached is not None:
        return cached
    out = []
    for ep in (('/historical/trades',) if end <= cutoff else ('/markets/trades', '/historical/trades')):
        cursor = None
        while True:
            q = {'ticker': ticker, 'min_ts': start, 'max_ts': end, 'limit': 1000}
            if cursor:
                q['cursor'] = cursor
            d = kalshi.get(ep, q)
            for t in d.get('trades') or []:
                out.append({'ts': kalshi._ts(t['created_time']), 'id': t.get('trade_id'),
                            'yes': float(t.get('yes_price_dollars', t.get('yes_price', 0)) or 0),
                            'count': float(t.get('count_fp', t.get('count', 0)) or 0), 'taker': t.get('taker_side')})
            cursor = d.get('cursor')
            if not cursor or not d.get('trades'):
                break
        if out:
            break
    out = list({f['id'] or (f['ts'], f['yes'], f['count']): f for f in out}.values())
    kalshi._write_cache(path, out)
    return out


def poly_minutes(token: str, start: int, end: int) -> list[dict]:
    path = CACHE / 'poly_minutes' / f'{token[:40]}_{start}_{end}.json'
    cached = kalshi._read_cache(path)
    if cached is not None:
        return cached
    q = f'market={token}&startTs={start}&endTs={end}&fidelity=1'
    hist = (kp.poly_get(f'{em.CLOB}/prices-history?{q}') or {}).get('history') or []
    kalshi._write_cache(path, hist)
    return hist


def game_fills(g: dict, cutoff: int, max_age: int) -> list[dict]:
    start, end = g['start'] - PRE_START_S, g['start'] - END_BEFORE_S
    tokens = json.loads(g['poly']['market']['clobTokenIds'])
    hist = poly_minutes(tokens[g['mapping'][0]], start - max_age, end)
    pt = np.array([h['t'] for h in hist], float)
    pp = np.array([h['p'] for h in hist], float)
    order = np.argsort(pt)
    pt, pp = pt[order], pp[order]
    rows = []
    for k, m in enumerate(g['kalshi']['markets']):
        won = m['result'] == 'yes'
        for f in kalshi_fills(m['ticker'], start, end, cutoff):
            if f['taker'] not in ('yes', 'no') or f['count'] <= 0:
                continue
            i = np.searchsorted(pt, f['ts'], side='right') - 1
            if i < 0 or f['ts'] - pt[i] > max_age:
                continue
            p_k = pp[i] if k == 0 else 1 - pp[i]   # Polymarket price of "Kalshi market k's team wins"
            if f['taker'] == 'yes':
                taker_price, poly_side, maker_wins = f['yes'], p_k, not won
            else:
                taker_price, poly_side, maker_wins = 1 - f['yes'], 1 - p_k, won
            rows.append({'event': g['kalshi']['event_ticker'], 'date': g['kalshi']['date'].isoformat(),
                         'league': g['league'], 'ts': f['ts'], 'taker_price': taker_price, 'poly': poly_side,
                         'gap': taker_price - poly_side, 'maker_price': 1 - taker_price,
                         'maker_wins': float(maker_wins), 'w': min(f['count'], 100.0), 'count': f['count'],
                         'hold_days': max(3600, g['start'] + 3 * 3600 - f['ts']) / DAY})
    return rows


def build(window: tuple[str, str], cfg: dict) -> tuple[pd.DataFrame, dict]:
    games, report = kp.build_sample(kp.PER_LEAGUE)
    games = [g for g in games if window[0] <= g['kalshi']['date'].isoformat() <= window[1]]
    cutoff = kalshi._ts(kalshi.get('/historical/cutoff')['trades_created_ts'])
    t0 = time.time()
    rows = []
    with ThreadPoolExecutor(8) as ex:
        for i, r in enumerate(ex.map(lambda g: game_fills(g, cutoff, cfg['poly_max_age']), games)):
            rows += r
            if (i + 1) % 200 == 0:
                print(f'  fills: {i + 1}/{len(games)} games, {kalshi.STATS} {time.time() - t0:.0f}s', flush=True)
    df = pd.DataFrame(rows)
    lo, hi = cfg['band']
    if len(df):
        df = df[(df['taker_price'] >= lo) & (df['taker_price'] <= hi)]
    sample = {'window': list(window), 'games': len(games), 'games_with_fills': int(df['event'].nunique()) if len(df) else 0,
              'fills': len(df), 'games_by_league': {lg: sum(g['league'] == lg for g in games) for lg in sorted({g['league'] for g in games})},
              'gap_quantiles': {str(q): float(df['gap'].quantile(q)) for q in (0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99)} if len(df) else {}}
    return df, sample


# ---------------------------------------------------------------- stats

def stats(r: pd.DataFrame, haircut: float) -> dict:
    out = {'fills': len(r), 'events': int(r['event'].nunique()) if len(r) else 0}
    if len(r) < 2:
        return out
    x = r['maker_wins'].to_numpy() - r['maker_price'].to_numpy() - maker_fee(r['maker_price']) - haircut
    w = r['w'].to_numpy()
    cap = (w * r['maker_price'].to_numpy() * r['hold_days'].to_numpy()).sum()
    out.update({'contracts': float(w.sum()), 'mean_pnl': float((w * x).sum() / w.sum()),
                't_event': wcluster_t(x, w, r['event']), 't_date': wcluster_t(x, w, r['date']),
                'maker_win_rate': float((w * r['maker_wins']).sum() / w.sum()),
                'mean_maker_price': float((w * r['maker_price']).sum() / w.sum()),
                'mean_gap': float((w * r['gap']).sum() / w.sum()),
                'roc_ann': float((w * x).sum() / cap * 365) if cap > 0 else None})
    return out


def rule_stats(df: pd.DataFrame, gap: float, haircut: float) -> dict:
    return {'min_gap': gap} | stats(df[df['gap'] >= gap - 1e-9] if len(df) else df, haircut)


def evaluate(df: pd.DataFrame, cfg: dict) -> dict:
    return {'grid': [rule_stats(df, g, cfg['haircut']) for g in cfg['gaps']],
            'no_haircut': [rule_stats(df, g, 0.0) for g in cfg['gaps']],
            'mirror_taker_paid_less': [{'min_gap': g} | stats(df[df['gap'] <= -g + 1e-9], cfg['haircut']) for g in cfg['gaps']],
            'all_fills': stats(df, cfg['haircut']),
            'by_league_gap_0.02': [{'league': lg} | stats(x[x['gap'] >= 0.02 - 1e-9], cfg['haircut'])
                                   for lg, x in df.groupby('league')] if len(df) else []}


def select(grid: list[dict], min_fills: int, min_events: int) -> dict | None:
    ok = [g for g in grid if g['fills'] >= min_fills and g['events'] >= min_events and
          isinstance(g.get('t_event'), float) and math.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def verdict(hold: dict, cash: float | None) -> tuple[str, str]:
    if hold.get('events', 0) < 50:
        return 'inconclusive', f"The selected rule traded only {hold.get('events', 0)} holdout games (needs 50)."
    bar = None if cash is None else cash + CASH_SPREAD
    if (hold.get('mean_pnl', 0) > 0 and hold.get('t_event', 0) >= 2 and hold.get('t_date', 0) >= 2
            and bar is not None and (hold.get('roc_ann') or -1) >= bar):
        return 'edge', 'The dev-selected rule clears the holdout bar: net > 0, clustered t >= 2 and the cash bar.'
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after the stressed fee and haircut.'


# ---------------------------------------------------------------- run

def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study', 'config': {'min_gap': g['min_gap']},
                             'start': window[0], 'end': window[1], 'trades': g['fills'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'roc_ann': g.get('roc_ann')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    df, sample = build(tuple(cfg['dev']), cfg)
    ev = evaluate(df, cfg)
    append_trials(ev['grid'], cfg['dev'], at, {'pairs': df, 'sample': sample}, provenance)
    sel = select(ev['grid'], cfg['min_fills'], cfg['min_events'])
    reason = 'Development window only; the holdout has not been looked at. ' + (
        f"Dev-selected rule: gap >= {sel['min_gap']:.2f}, {sel['fills']} fills / {sel['events']} games, "
        f"{100 * sel['mean_pnl']:+.2f}c per contract, game t {sel['t_event']:.2f}, date t {sel['t_date']:.2f}."
        if sel else 'No rule reached the minimum fills and games on dev.')
    return {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample},
            'rules': {**ev, 'selected': sel}, 'summary': {'verdict_reason': reason}, 'holdout': None}


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    sel = (res.get('rules') or {}).get('selected')
    if not sel:
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    df, sample = build(tuple(cfg['holdout']), cfg)
    hold = rule_stats(df, sel['min_gap'], cfg['haircut'])
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD, 'cash_reason': cash_err,
                      'diagnostics': evaluate(df, cfg)}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def _row(g: dict, key: str = 'min_gap') -> str:
    label = f"{g[key]:.2f}" if isinstance(g.get(key), float) else str(g.get(key, 'all'))
    if 'mean_pnl' not in g:
        return f"| {label} | {g['fills']} | {g['events']} | — | — | — | — | — | — |"
    roc = '—' if g.get('roc_ann') is None else f"{g['roc_ann']:+.1%}"
    return (f"| {label} | {g['fills']} | {g['events']} | {100 * g['mean_pnl']:+.2f}c | {g['t_event']:.2f} | "
            f"{g['t_date']:.2f} | {g['maker_win_rate']:.1%} | {100 * g['mean_gap']:+.1f}c | {roc} |")


HEAD = ['| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|']


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    r = res['rules']
    lines = ['# Kalshi fills away from Polymarket: the maker side', '', f"**{res['summary']['verdict_reason']}**", '',
             f"Sample: {d['games']} matched games ({d['games_by_league']}), {d['games_with_fills']} with fills, ET dates "
             f"{d['window'][0]}..{d['window'][1]}; {d['fills']} Kalshi fills from 24h to 10 min before the start with a "
             f"Polymarket minute price at most 10 min old. Gap quantiles (taker price - Polymarket): {d['gap_quantiles']}.", '',
             'Costs: the maker side price, a stressed maker fee ceil_4dp(0.0175 x 100 x P(1-P))/100 and a 1c queue haircut; '
             'weight min(count, 100) per fill. Capital is locked from the fill to start + 3h.', '',
             '## Rules on the development window (every row is a trial)', ''] + HEAD + [_row(g) for g in r['grid']]
    lines += ['', '## Diagnostics (dev, not trials)', '', 'Without the haircut:', ''] + HEAD + [_row(g) for g in r['no_haircut']]
    lines += ['', 'Mirror (the taker paid less than Polymarket by at least the gap):', ''] + HEAD + \
             [_row(g) for g in r['mirror_taker_paid_less']]
    lines += ['', 'Every fill:', ''] + HEAD + [_row(r['all_fills'] | {'min_gap': 'all'})]
    lines += ['', 'By league, gap >= 0.02:', ''] + HEAD + [_row(g, 'league') for g in r['by_league_gap_0.02']]
    h = res.get('holdout')
    if h:
        hd = res['sample']['holdout']
        lines += ['', '## Holdout (one look)', '',
                  f"{hd['games']} games, {hd['fills']} fills, {hd['window'][0]}..{hd['window'][1]}; mean 13-week T-bill "
                  f"{h['cash_rate']:.2%}, cash bar {h['cash_bar']:.2%}.", ''] + HEAD + [_row(h['selected'])]
        lines += ['', '### Every rule on the holdout (diagnostic, not trials)', ''] + HEAD + [_row(g) for g in h['diagnostics']['grid']]
    lines += ['', '## Caveats', '',
              '- Polymarket minute prices are the venue\'s own price series (last trade or mid), not a quote we could hit.',
              '- Population maker return: a new maker sits behind the queue; the 1c haircut stands in for that.',
              '- Games are the event clusters; t is also clustered by ET date.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.kalshi_poly_gap')
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule')
    ap.add_argument('--force', action='store_true', help='re-run a holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    path = RESULTS / f'{STUDY}.json'
    res = holdout(json.loads(path.read_text()), cfg, args.force) if args.holdout else develop(cfg)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])


if __name__ == '__main__':
    main()

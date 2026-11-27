"""Forward shadow of the Kalshi maker side in the Mentions, Economics and Financials series (ADR 0023).

    python -m lab.research.studies.kalshi_maker_forward --status    # counts so far in the forward window (no P&L)
    python -m lab.research.studies.kalshi_maker_forward --replay    # mechanics replay on the dev window (seen data, not evidence)
    python -m lab.research.studies.kalshi_maker_forward --look      # the one look, on or after fixed.look_after
                                                           # (earlier needs --force and is recorded as early_look)

Experiment ``lab/experiments/kalshi-maker-categories-forward.toml``. No account, key or order: Kalshi's public tape.

* Markets: every settled market of a series whose ``/series`` category is in ``fixed.categories`` (not KXMVE), closing
  between the window start and its end + 8 days; result yes/no; scheduled expiry known.
* Fills: every fill on those markets (not a sample) with 0 < scheduled expiry - fill time <= 7 days and the fill's
  created time in the window. The maker holds the side opposite the taker.
* One rule: taker price <= ``fixed.max_taker_price``. P&L, fee, haircut, weights and the bar as ``lab.research.studies.kalshi_maker``.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.predmarkets import kalshi
from lab.research.studies import kalshi_maker as km
from lab.research.studies.kalshi_poly_gap import kalshi_fills

EXPERIMENT = 'kalshi-maker-categories-forward'
STUDY = 'kalshi_maker_forward'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CLOSE_SLACK_DAYS = 8
DAY = 86400


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'categories': list(f['categories']),
            'max_taker_price': float(f['max_taker_price']), 'max_days': int(f['max_days_to_expiry']),
            'haircut': float(f['haircut']), 'look_after': f['look_after']}


def _day_ts(d: str) -> int:
    x = date.fromisoformat(d)
    return int(datetime(x.year, x.month, x.day, tzinfo=timezone.utc).timestamp())


def markets(window: tuple[str, str], categories: list[str]) -> list[dict]:
    series = [s['ticker'] for s in kalshi.all_series(refresh=True)
              if s.get('category') in categories and not s['ticker'].startswith('KXMVE')]
    lo, hi = _day_ts(window[0]), _day_ts(window[1]) + (1 + CLOSE_SLACK_DAYS) * DAY
    with ThreadPoolExecutor(8) as ex:
        lists = list(ex.map(lambda s: kalshi.settled_markets(s, lo, hi), series))
    cat = {s['ticker']: s.get('category') for s in kalshi.all_series()}
    out = []
    for s, ms in zip(series, lists):
        for m in ms:
            if m.get('result') in ('yes', 'no') and m.get('expected_expiration_time'):
                out.append(m | {'series': s, 'category': cat.get(s)})
    return out


def fills(mk: list[dict], window: tuple[str, str], max_days: int) -> pd.DataFrame:
    lo, hi = _day_ts(window[0]), _day_ts(window[1]) + DAY
    cutoff = kalshi._ts(kalshi.get('/historical/cutoff')['trades_created_ts'])

    def one(m):
        exp = kalshi._ts(m['expected_expiration_time'])
        start, end = max(lo, exp - max_days * DAY), min(hi, exp)
        if start >= end:
            return []
        close = kalshi._ts(m['close_time']) if m.get('close_time') else exp
        return [f | {'ticker': m['ticker'], 'event_ticker': m['event_ticker'], 'category': m['category'],
                     'result': m['result'], 'expiry': exp, 'close': close}
                for f in kalshi_fills(m['ticker'], start, end, cutoff)]

    with ThreadPoolExecutor(8) as ex:
        rows = [r for rs in ex.map(one, mk) for r in rs]
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df[df['taker'].isin(['yes', 'no']) & (df['count'] > 0) & (df['ts'] >= lo) & (df['ts'] < hi)]
    df = df[(df['expiry'] - df['ts'] > 0) & (df['expiry'] - df['ts'] <= max_days * DAY)].copy()
    df['taker_price'] = np.where(df['taker'] == 'yes', df['yes'], 1 - df['yes'])
    df['maker_price'] = 1 - df['taker_price']
    df['maker_wins'] = (df['result'] != df['taker']).astype(float)
    df['w'] = df['count'].clip(upper=100)
    df['hold_days'] = (df['close'] - df['ts']).clip(lower=3600) / DAY
    df['date'] = pd.to_datetime(df['ts'], unit='s', utc=True).dt.date.astype(str)
    df['segment'] = 'all'
    return df[(df['maker_price'] > 0) & (df['maker_price'] < 1)]


def build(window: tuple[str, str], cfg: dict) -> tuple[pd.DataFrame, dict]:
    mk = markets(window, cfg['categories'])
    df = fills(mk, window, cfg['max_days'])
    rule = df[df['taker_price'] <= cfg['max_taker_price'] + 1e-9] if len(df) else df
    counts = {'window': list(window), 'markets_listed': len(mk), 'fills': len(df), 'rule_fills': len(rule),
              'rule_events': int(rule['event_ticker'].nunique()) if len(rule) else 0,
              'rule_by_category': {c: int(n) for c, n in rule['category'].value_counts().items()} if len(rule) else {}}
    return df, counts


MICRO_COLUMNS = ('ticker', 'event_ticker', 'ts', 'yes', 'taker', 'count', 'w', 'taker_price', 'maker_price',
                 'maker_wins', 'close', 'hold_days')


def _micro(df: pd.DataFrame, cfg: dict) -> dict:
    """``microstructure``, or its error: a diagnostic never stops the one look."""
    try:
        return microstructure(df, cfg)
    except Exception as e:  # noqa: BLE001 - diagnostics only; the verdict does not read them
        return {'error': f'{type(e).__name__}: {e}'[:200]}


def _r(x, nd: int = 4):
    return None if x is None or not np.isfinite(x) else round(float(x), nd)


def microstructure(df: pd.DataFrame, cfg: dict) -> dict:
    """Diagnostics beside the verdict, never part of it (the bar is ``km.verdict`` on ``selected``, pre-registered):

    * ``fill_rate``: the rule's share of the window's fills and contracts, and of the listed markets that had a rule
      fill: how often a resting order at the rule's prices would have been hit on the public tape (an upper bound:
      the tape shows trades that happened, not the queue in front of a new order).
    * ``adverse_selection``: the maker side's mark-out per contract (YES dollars turned to the maker's side) against
      the market's next trade (``next``), its trade an hour or more later (``h1``) and settlement (``settle``, the gross
      result before fees). A negative short mark-out means takers trade ahead of moves: the maker is picked off.
    * ``inventory``: the capital the rule's positions tie up (maker price x capped contracts, from fill to close),
      its peak and the peak share in one event, the worst event's gross P&L, and the mean hold in days."""
    b = cfg['max_taker_price']
    if df is None or not len(df):
        return {'fill_rate': None, 'adverse_selection': None, 'inventory': None}
    missing = sorted(set(MICRO_COLUMNS) - set(df.columns))
    if missing:
        return {'fill_rate': None, 'adverse_selection': None, 'inventory': None, 'unavailable': f'no column {missing}'}
    d = df.sort_values(['ticker', 'ts']).copy()
    rule = d['taker_price'] <= b + 1e-9
    listed = d['ticker'].nunique()
    fill_rate = {'fills': _r(rule.mean()), 'contracts': _r(d.loc[rule, 'count'].sum() / d['count'].sum()),
                 'markets_hit': _r(d.loc[rule, 'ticker'].nunique() / listed) if listed else None}
    # the maker holds the side opposite the taker: its value in YES terms is yes (maker NO when the taker bought YES)
    maker_yes = d['taker'] == 'no'
    value = lambda yes: np.where(maker_yes, yes, 1 - yes)  # noqa: E731
    nxt = d.groupby('ticker')['yes'].shift(-1)
    ts_next = d.groupby('ticker')['ts'].shift(-1)
    later = []
    for _, g in d.groupby('ticker', sort=False):
        ts, ys = g['ts'].to_numpy(), g['yes'].to_numpy()
        idx = np.searchsorted(ts, ts + 3600, side='left')
        later.append(pd.Series(np.where(idx < len(ts), ys[np.minimum(idx, len(ts) - 1)], np.nan), index=g.index))
    h1 = pd.concat(later).reindex(d.index)
    w = d['w'].where(rule, 0.0)
    mark = lambda yes: pd.Series(value(yes) - d['maker_price'].to_numpy(), index=d.index)  # noqa: E731

    def wmean(x: pd.Series):
        ok = x.notna() & (w > 0)
        return _r((x[ok] * w[ok]).sum() / w[ok].sum()) if ok.any() else None

    adverse = {'next': wmean(mark(nxt)), 'h1': wmean(mark(h1)),
               'settle': wmean(pd.Series(d['maker_wins'] - d['maker_price'], index=d.index)),
               'next_seconds_median': _r(float((ts_next - d['ts'])[rule].median()), 0) if rule.any() else None}
    r = d[rule]
    inventory = None
    if len(r):
        cap = r['maker_price'] * r['w']
        events = sorted(set(r['ts']) | set(r['close']))
        opened = pd.Series(cap.to_numpy(), index=r['ts']).groupby(level=0).sum()
        closed = pd.Series(cap.to_numpy(), index=r['close']).groupby(level=0).sum()
        open_cap = (opened.reindex(events, fill_value=0) - closed.reindex(events, fill_value=0)).cumsum()
        by_event = r.assign(cap=cap, pnl=(r['maker_wins'] - r['maker_price']) * r['w']).groupby('event_ticker')
        peak = float(open_cap.max())
        inventory = {'peak_capital': _r(peak, 2), 'mean_capital': _r(float(open_cap.mean()), 2),
                     'peak_event_share': _r(float(by_event['cap'].sum().max()) / float(cap.sum())) if cap.sum() else None,
                     'worst_event_pnl': _r(float(by_event['pnl'].sum().min()), 2),
                     'events': int(r['event_ticker'].nunique()), 'mean_hold_days': _r(float(r['hold_days'].mean()), 2)}
    return {'fill_rate': fill_rate, 'adverse_selection': adverse, 'inventory': inventory}


def evaluate(df: pd.DataFrame, cfg: dict) -> dict:
    b, h = cfg['max_taker_price'], cfg['haircut']
    out = {'selected': km.rule_stats(df, b, 'all', h), 'no_haircut': km.rule_stats(df, b, 'all', 0.0),
           'by_category': [{'category': c} | km.rule_stats(x, b, 'all', h) for c, x in df.groupby('category')],
           'microstructure': _micro(df, cfg)}
    return out


def status(cfg: dict) -> dict:
    """Counts only, never P&L: the forward window so far."""
    today = datetime.now(timezone.utc).date() - timedelta(days=1)
    end = min(date.fromisoformat(cfg['holdout'][1]), today).isoformat()
    if end < cfg['holdout'][0]:
        return {'window': [cfg['holdout'][0], end], 'note': 'the forward window has not started'}
    _, counts = build((cfg['holdout'][0], end), cfg)
    return counts | {'note': 'counts only; settled markets so far; no P&L until the look'}


def replay(cfg: dict) -> dict:
    df, counts = build(tuple(cfg['dev']), cfg)
    return {'counts': counts, 'rules': evaluate(df, cfg) if len(df) else {},
            'note': 'mechanics replay on data kalshi-maker-longshot already read: not evidence, no verdict, no trial'}


def look(res: dict, cfg: dict, force: bool, today: date | None = None) -> dict:
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the look was already taken on {res['holdout']['at']}; re-running needs --force "
                         'and is recorded as contaminated')
    today = today or datetime.now(timezone.utc).date()
    early = today < date.fromisoformat(cfg['look_after'])
    if early and not force:
        raise SystemExit(f"{EXPERIMENT}: the look is on or after {cfg['look_after']}; earlier needs --force and fails")
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    df, counts = build(tuple(cfg['holdout']), cfg)
    ev = evaluate(df, cfg) if len(df) else {'selected': {'fills': 0, 'events': 0}}
    sel = ev['selected']
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = km.verdict(sel, cash)
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'max_taker_price': cfg['max_taker_price'], 'categories': cfg['categories']},
                             'start': cfg['holdout'][0], 'end': cfg['holdout'][1], 'trades': sel.get('fills'),
                             'events': sel.get('events'), 'mean_pnl': sel.get('mean_pnl'), 't_stat': sel.get('t_event'),
                             't_date': sel.get('t_date'), 'roc_ann': sel.get('roc_ann')}],
                           registry.input_fingerprint({'fills': df, 'counts': counts, 'cash': cash}), provenance,
                           path=TRIALS)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': sel, 'counts': counts, 'diagnostics': ev, 'early_look': early,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + km.CASH_SPREAD, 'cash_reason': cash_err}
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = 'no edge' if (res['contaminated'] or early) else v
    res['summary'] = {'verdict_reason': why + (' (early or repeated look: fails by rule)' if res['verdict'] != v else '')}
    return res


def write_markdown(res: dict, path) -> None:
    lines = ['# Forward shadow: Kalshi maker side in Mentions, Economics and Financials (ADR 0023)', '',
             f"**{(res.get('summary') or {}).get('verdict_reason', 'Forward window open; no look yet.')}**", '',
             'One rule (taker price <= 20c, within 7 days of scheduled expiry), every fill in the three categories. '
             'Costs as kalshi-maker-longshot: stressed maker fee on every series, 1c queue haircut.', '']
    if res.get('status'):
        lines += ['## Forward window so far (counts only, no P&L)', '', '```', json.dumps(res['status'], indent=1), '```', '']
    if res.get('replay'):
        lines += ['## Mechanics replay (seen data, not evidence)', '', '```',
                  json.dumps(res['replay'], indent=1, default=str), '```', '']
    if res.get('holdout'):
        h = res['holdout']
        lines += ['## The look', '', km.HEAD[0], km.HEAD[1], km._row(h['selected'] | {'max_taker_price': 0.20}), '',
                  f"Mean 13-week T-bill {h['cash_rate']}, cash bar {h['cash_bar']}.", '',
                  '## Fill rate, adverse selection and inventory (diagnostics, not the verdict)', '', '```',
                  json.dumps((h.get('diagnostics') or {}).get('microstructure'), indent=1, default=str), '```', '']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.kalshi_maker_forward')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--status', action='store_true')
    g.add_argument('--replay', action='store_true')
    g.add_argument('--look', action='store_true')
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args(argv)
    if args.look:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    path = RESULTS / f'{STUDY}.json'
    res = json.loads(path.read_text()) if path.exists() else {'experiment': EXPERIMENT, 'study': STUDY, 'holdout': None}
    if args.status:
        res['status'] = status(cfg)
    elif args.replay:
        res['replay'] = replay(cfg)
    else:
        res = look(res, cfg, args.force)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(json.dumps(res.get('status') or (res.get('replay') or {}).get('counts') or res.get('summary'), default=str))


if __name__ == '__main__':
    main()

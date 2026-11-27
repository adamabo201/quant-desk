"""The maker side of Kalshi fills against longshot takers (Snowberg & Wolfers 2010; Burgi, Deng & Whelan 2025).

    python -m lab.research.studies.kalshi_maker              # development window only (appends the 8 trials)
    python -m lab.research.studies.kalshi_maker --holdout    # the one holdout look of the dev-selected rule
                                                    # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/kalshi-maker-longshot.toml`` (pre-registered 2026-10-23).

* Tape: Kalshi's public trades (``/historical/trades`` before the exchange's historical cutoff, ``/markets/trades``
  after), sampled as ``slices_per_day`` one-minute slices per UTC day at minutes drawn with a fixed seed; at most
  ``max_fills_per_slice`` fills per slice, newest first. Sampling by clock time keeps the sample volume-weighted.
* Markets: each fill's market from ``/historical/markets?tickers=`` or ``/markets?tickers=``; result yes/no, not a
  KXMVE combo, scheduled expiry known, and the fill within 7 days before that scheduled expiry.
* Maker side: opposite the taker. A taker who bought YES at p left the maker holding NO at 1 - p.
  P&L per contract = 1 if the maker side wins else 0, minus its price, the stressed maker fee (0.0175 on every series,
  100-lot rounding) and a 1c queue haircut. Weight min(count, 100) contracts per fill.
* Rules: max taker price in {0.10, 0.20, 0.35, 1.00} x segment {fast (fifteen_min/hourly series), slow}. Every rule
  is a trial. The dev-selected rule (highest event-clustered t with >= 1000 fills and >= 100 events) gets one look.
* Bar: holdout net > 0, >= 50 events, event- and date-clustered t >= 2, and annualized return on locked capital
  >= the mean 13-week T-bill over the holdout + 2%/yr.
"""
from __future__ import annotations

import argparse
import json
import math
import random
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.predmarkets import kalshi

EXPERIMENT = 'kalshi-maker-longshot'
STUDY = 'kalshi_maker'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = kalshi.CACHE / 'maker'
FAST = {'fifteen_min', 'hourly'}
MAX_DAYS_TO_EXPIRY = 7
CASH_SPREAD = 0.02
BATCH = 100
DAY = 86400


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'bands': list(exp.grid['max_taker_price']),
            'segments': list(exp.grid['segment']), 'slices_per_day': int(f['slices_per_day']),
            'slice_s': int(f['slice_seconds']), 'max_fills': int(f['max_fills_per_slice']), 'seed': int(f['seed']),
            'haircut': float(f['haircut']), 'min_fills': int(f['min_fills']), 'min_events': int(f['min_events'])}


# ---------------------------------------------------------------- tape

def slice_starts(window: tuple[str, str], cfg: dict) -> list[int]:
    """The sampled slice start times (epoch seconds): fixed minutes per UTC day, drawn per day with the seed."""
    out = []
    d, end = date.fromisoformat(window[0]), date.fromisoformat(window[1])
    while d <= end:
        rng = random.Random(f"{cfg['seed']}-{d.isoformat()}")
        base = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
        out += [base + 60 * m for m in sorted(rng.sample(range(1440), cfg['slices_per_day']))]
        d += timedelta(days=1)
    return out


def cutoff_ts() -> int:
    return kalshi._ts(kalshi.get('/historical/cutoff')['trades_created_ts'])


def fetch_slice(start: int, cfg: dict, cutoff: int) -> list[dict]:
    path = CACHE / 'tape' / f"{start}_{cfg['slice_s']}_{cfg['max_fills']}.json"
    cached = kalshi._read_cache(path)
    if cached is not None:
        return cached
    endpoint = '/historical/trades' if start + cfg['slice_s'] <= cutoff else '/markets/trades'
    fills, cursor = [], None
    while len(fills) < cfg['max_fills']:
        q = {'min_ts': start, 'max_ts': start + cfg['slice_s'], 'limit': 1000}
        if cursor:
            q['cursor'] = cursor
        d = kalshi.get(endpoint, q)
        for t in d.get('trades') or []:
            fills.append({'ticker': t['ticker'], 'ts': kalshi._ts(t['created_time']),
                          'yes': float(t.get('yes_price_dollars', t.get('yes_price', 0)) or 0),
                          'count': float(t.get('count_fp', t.get('count', 0)) or 0), 'taker': t.get('taker_side')})
        cursor = d.get('cursor')
        if not cursor or not d.get('trades'):
            break
    fills = fills[:cfg['max_fills']]
    kalshi._write_cache(path, fills)
    return fills


def market_info(tickers: list[str]) -> dict[str, dict]:
    """Result, event, scheduled expiry and close per ticker, cached in one file."""
    path = CACHE / 'markets.json'
    known: dict[str, dict] = kalshi._read_cache(path) or {}
    todo = [t for t in tickers if t not in known]
    keep = ('event_ticker', 'result', 'expected_expiration_time', 'close_time', 'status')

    def one(batch: list[str]) -> dict[str, dict]:
        got = {}
        for ep in ('/historical/markets', '/markets'):
            left = [t for t in batch if t not in got]
            if not left:
                break
            for m in kalshi.get(ep, {'tickers': ','.join(left), 'limit': 1000}).get('markets') or []:
                got[m['ticker']] = {k: m.get(k) for k in keep}
        return got | {t: {} for t in batch if t not in got}

    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    with ThreadPoolExecutor(8) as ex:
        for i, got in enumerate(ex.map(one, batches)):
            known.update(got)
            if i % 200 == 199:
                kalshi._write_cache(path, known)
    kalshi._write_cache(path, known)
    return known


def build(window: tuple[str, str], cfg: dict) -> tuple[pd.DataFrame, dict]:
    starts = slice_starts(window, cfg)
    cutoff = cutoff_ts()
    with ThreadPoolExecutor(8) as ex:
        slices = list(ex.map(lambda s: fetch_slice(s, cfg, cutoff), starts))
    fills = pd.DataFrame([f for s in slices for f in s])
    sample = {'window': list(window), 'slices': len(starts), 'fills_read': len(fills),
              'slices_capped': int(sum(len(s) >= cfg['max_fills'] for s in slices))}
    if fills.empty:
        return fills, sample
    fills = fills[~fills['ticker'].str.startswith('KXMVE')]
    info = market_info(sorted(fills['ticker'].unique()))
    freq = {s['ticker']: s.get('frequency') for s in kalshi.all_series()}
    cat = {s['ticker']: s.get('category') for s in kalshi.all_series()}
    m = pd.DataFrame.from_dict(info, orient='index')
    m.index.name = 'ticker'
    df = fills.join(m, on='ticker')
    df = df[df['result'].isin(['yes', 'no']) & df['taker'].isin(['yes', 'no'])]
    df['expiry'] = df['expected_expiration_time'].map(lambda x: kalshi._ts(x) if x else np.nan)
    df['close'] = df['close_time'].map(lambda x: kalshi._ts(x) if x else np.nan)
    df = df[df['expiry'].notna()]
    to_exp = df['expiry'] - df['ts']
    df = df[(to_exp > 0) & (to_exp <= MAX_DAYS_TO_EXPIRY * DAY)].copy()
    df['series'] = df['ticker'].str.split('-').str[0]
    df['segment'] = np.where(df['series'].map(freq).isin(FAST), 'fast', 'slow')
    df['category'] = df['series'].map(cat).fillna('unknown')
    df['taker_price'] = np.where(df['taker'] == 'yes', df['yes'], 1 - df['yes'])
    df['maker_price'] = 1 - df['taker_price']
    df['maker_wins'] = (df['result'] != df['taker']).astype(float)
    df['w'] = df['count'].clip(upper=100)
    df['hold_days'] = ((df['close'].fillna(df['expiry']) - df['ts']).clip(lower=3600)) / DAY
    df['date'] = pd.to_datetime(df['ts'], unit='s', utc=True).dt.date.astype(str)
    df = df[(df['maker_price'] > 0) & (df['maker_price'] < 1) & (df['w'] > 0)]
    sample.update({'fills_used': len(df), 'events': int(df['event_ticker'].nunique()),
                   'markets': int(df['ticker'].nunique()), 'series': int(df['series'].nunique())})
    return df, sample


# ---------------------------------------------------------------- stats

def maker_fee(price) -> np.ndarray:
    """Stressed maker fee per contract: ceil_4dp(0.0175 x 100 x P x (1 - P)) / 100, on every series."""
    p = np.asarray(price, float)
    return np.ceil(np.round(kalshi.MAKER_RATE * 100 * p * (1 - p) * 10_000, 6)) / 10_000 / 100


def wcluster_t(x, w, clusters) -> float:
    """Weighted mean / cluster-robust (CR1) standard error."""
    x, w = np.asarray(x, float), np.asarray(w, float)
    if len(x) < 2 or w.sum() <= 0:
        return float('nan')
    mu = float((w * x).sum() / w.sum())
    _, inv = np.unique(np.asarray(clusters), return_inverse=True)
    s = np.bincount(inv, weights=w * (x - mu))
    g = len(s)
    if g < 2:
        return float('nan')
    se = math.sqrt(g / (g - 1) * float((s ** 2).sum())) / w.sum()
    return mu / se if se > 0 else float('nan')


def pnl(df: pd.DataFrame, haircut: float) -> np.ndarray:
    return df['maker_wins'].to_numpy() - df['maker_price'].to_numpy() - maker_fee(df['maker_price']) - haircut


def rule_stats(df: pd.DataFrame, band: float, segment: str, haircut: float, sample_days: float | None = None,
               slices_per_day: int = 4) -> dict:
    r = df[(df['taker_price'] <= band + 1e-9) & (df['segment'] == segment)]
    out = {'max_taker_price': band, 'segment': segment, 'fills': len(r), 'events': int(r['event_ticker'].nunique())}
    if len(r) < 2:
        return out
    x, w = pnl(r, haircut), r['w'].to_numpy()
    cap = (w * r['maker_price'].to_numpy() * r['hold_days'].to_numpy()).sum()
    out.update({'contracts': float(w.sum()), 'mean_pnl': float((w * x).sum() / w.sum()),
                't_event': wcluster_t(x, w, r['event_ticker']), 't_date': wcluster_t(x, w, r['date']),
                'maker_win_rate': float((w * r['maker_wins']).sum() / w.sum()),
                'mean_maker_price': float((w * r['maker_price']).sum() / w.sum()),
                'mean_hold_days': float((w * r['hold_days']).sum() / w.sum()),
                'roc_ann': float((w * x).sum() / cap * 365) if cap > 0 else None})
    if sample_days:
        # the sampled minutes are slices_per_day / 1440 of each day: scale notional up to a full day
        out['maker_notional_per_day'] = float((r['count'] * r['maker_price']).sum() / sample_days * 1440 / slices_per_day)
    return out


def select(grid: list[dict], min_fills: int, min_events: int) -> dict | None:
    ok = [g for g in grid if g['fills'] >= min_fills and g['events'] >= min_events and
          isinstance(g.get('t_event'), float) and math.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def by_category(df: pd.DataFrame, band: float, haircut: float) -> list[dict]:
    out = []
    for c, r in df[df['taker_price'] <= band + 1e-9].groupby('category'):
        if len(r) < 50:
            continue
        x, w = pnl(r, haircut), r['w'].to_numpy()
        out.append({'category': c, 'fills': len(r), 'events': int(r['event_ticker'].nunique()),
                    'mean_pnl': float((w * x).sum() / w.sum()), 't_event': wcluster_t(x, w, r['event_ticker'])})
    return sorted(out, key=lambda r: -r['fills'])


def days(window) -> float:
    return (date.fromisoformat(window[1]) - date.fromisoformat(window[0])).days + 1


def evaluate(df: pd.DataFrame, cfg: dict, window) -> dict:
    n = days(window)
    grid = [rule_stats(df, b, s, cfg['haircut'], n, cfg['slices_per_day']) for b in cfg['bands'] for s in cfg['segments']]
    diag = [rule_stats(df, b, s, 0.0) for b in cfg['bands'] for s in cfg['segments']]
    return {'grid': grid, 'no_haircut': diag, 'by_category_le_0.20': by_category(df, 0.20, cfg['haircut'])}


def verdict(hold: dict, cash: float | None) -> tuple[str, str]:
    if hold.get('events', 0) < 50:
        return 'inconclusive', f"The selected rule traded only {hold.get('events', 0)} independent holdout events (needs 50)."
    bar = None if cash is None else cash + CASH_SPREAD
    ok = (hold.get('mean_pnl', 0) > 0 and hold.get('t_event', 0) >= 2 and hold.get('t_date', 0) >= 2
          and bar is not None and (hold.get('roc_ann') or -1) >= bar)
    if ok:
        return 'edge', 'The dev-selected rule clears the holdout bar: net > 0, clustered t >= 2 and the cash bar.'
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after the stressed fee and haircut.'


# ---------------------------------------------------------------- run

def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'max_taker_price': g['max_taker_price'], 'segment': g['segment']},
                             'start': window[0], 'end': window[1], 'trades': g['fills'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'roc_ann': g.get('roc_ann')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    df, sample = build(tuple(cfg['dev']), cfg)
    ev = evaluate(df, cfg, cfg['dev'])
    append_trials(ev['grid'], cfg['dev'], at, {'fills': df, 'sample': sample}, provenance)
    sel = select(ev['grid'], cfg['min_fills'], cfg['min_events'])
    reason = 'Development window only; the holdout has not been looked at. ' + (
        f"Dev-selected rule: taker price <= {sel['max_taker_price']:.2f}, {sel['segment']} series, {sel['fills']} fills / "
        f"{sel['events']} events, {100 * sel['mean_pnl']:+.2f}c per contract, event t {sel['t_event']:.2f}, "
        f"date t {sel['t_date']:.2f}." if sel else 'No rule reached the minimum fills and events on dev.')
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
    n = days(cfg['holdout'])
    hold = rule_stats(df, sel['max_taker_price'], sel['segment'], cfg['haircut'], n, cfg['slices_per_day'])
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD, 'cash_reason': cash_err,
                      'diagnostics': evaluate(df, cfg, cfg['holdout'])}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def _row(g: dict) -> str:
    if 'mean_pnl' not in g:
        return f"| {g['max_taker_price']:.2f} | {g['segment']} | {g['fills']} | {g['events']} | — | — | — | — | — | — |"
    roc = '—' if g.get('roc_ann') is None else f"{g['roc_ann']:+.1%}"
    return (f"| {g['max_taker_price']:.2f} | {g['segment']} | {g['fills']} | {g['events']} | {100 * g['mean_pnl']:+.2f}c | "
            f"{g['t_event']:.2f} | {g['t_date']:.2f} | {g['maker_win_rate']:.1%} | {g['mean_maker_price']:.3f} | {roc} |")


HEAD = ['| taker price <= | segment | fills | events | maker P&L/contract | t (event) | t (date) | maker win | maker price | ann. RoC |',
        '|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|']


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    lines = ['# Kalshi maker side against longshot takers', '', f"**{res['summary']['verdict_reason']}**", '',
             f"Data: Kalshi public trade tape, {d['slices']} one-minute slices over {d['window'][0]}..{d['window'][1]} "
             f"(4 per UTC day, fixed seed, at most 2,000 fills each; {d['slices_capped']} slices hit the cap): "
             f"{d['fills_read']} fills read, {d.get('fills_used', 0)} used within 7 days of scheduled expiry across "
             f"{d.get('markets', 0)} markets, {d.get('events', 0)} events, {d.get('series', 0)} series.", '',
             'Costs: the maker side price, a stressed maker fee ceil_4dp(0.0175 x 100 x P(1-P))/100 on every series, and '
             'a 1c queue haircut. Weight min(count, 100) per fill. Capital is locked from the fill to the close.', '',
             '## Rules on the development window (every row is a trial)', ''] + HEAD + \
            [_row(g) for g in res['rules']['grid']] + \
            ['', '## Same rules without the 1c haircut (diagnostic)', ''] + HEAD + [_row(g) for g in res['rules']['no_haircut']] + \
            ['', '## By category, taker price <= 0.20, with haircut (dev, diagnostic)', '',
             '| category | fills | events | maker P&L/contract | t (event) |', '|---|---:|---:|---:|---:|'] + \
            [f"| {c['category']} | {c['fills']} | {c['events']} | {100 * c['mean_pnl']:+.2f}c | {c['t_event']:.2f} |"
             for c in res['rules']['by_category_le_0.20']]
    h = res.get('holdout')
    if h:
        s = h['selected']
        hd = res['sample']['holdout']
        lines += ['', '## Holdout (one look)', '',
                  f"Window {hd['window'][0]}..{hd['window'][1]}: {hd['fills_read']} fills read, {hd.get('fills_used', 0)} used, "
                  f"{hd.get('events', 0)} events. Mean 13-week T-bill {h['cash_rate']:.2%}, cash bar {h['cash_bar']:.2%}.", ''] + \
                 HEAD + [_row(s)]
        if s.get('maker_notional_per_day') is not None:
            lines += ['', f"Maker notional in this rule, scaled from the sampled minutes: about ${s['maker_notional_per_day']:,.0f} per day."]
        lines += ['', '### Every rule on the holdout (diagnostic, not trials; only the selected row is the verdict)', ''] + \
            HEAD + [_row(g) for g in h['diagnostics']['grid']]
    lines += ['', '## Caveats', '',
              '- Population maker return: the tape shows what resting orders earned on average. A new maker joins the back '
              'of the queue and is filled more often when price moves through it; the 1c haircut stands in for that.',
              '- Fills are sampled by minute, so large-volume series dominate; t is clustered by event and by date.',
              '- The maker fee is charged on every series (most series charge makers nothing), so costs are stressed.',
              '- Kalshi pays interest on positions; it is ignored, so the cash comparison is conservative.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.kalshi_maker')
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

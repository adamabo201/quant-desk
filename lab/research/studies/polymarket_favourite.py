"""Buying the late favourite on Polymarket (ADR 0026; the favourite-longshot bias, Snowberg & Wolfers 2010).

    python -m lab.research.studies.polymarket_favourite              # development window only (appends the 6 trials)
    python -m lab.research.studies.polymarket_favourite --holdout    # the one holdout look of the dev-selected rule
                                                            # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/polymarket-favourite-taker.toml`` (pre-registered 2026-10-24). Data only: no key, no order.

* Draw: closed binary markets with volume >= $10k resolved (closedTime) 2025-01..2026-10-15, 300 per month, seeded,
  before any trade is read (``polymarket_tape.draw``).
* Entry: at endDate - lead (scheduled, never the resolution time), if the market is still open and ran longer than the
  lead, the first taker print within 6 hours. The outcome priced >= min_price at that print is bought at its price
  + 1c; skipped when none is, or when the price + 1c > 0.99. Windows split on the entry time.
* P&L per $1 contract: win (1/0) - price - 1c - 0.07 x P x (1 - P). Capital locked from entry to closedTime.
* Rules: min_price {0.80, 0.90, 0.95} x lead {1, 7} days. Dev-selected rule (highest event-clustered t with >= 200
  trades and >= 50 events) gets one look. Bar as kalshi_maker's ``verdict``.
"""
from __future__ import annotations

import argparse
import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.research.studies import polymarket_tape as tape
from lab.research.studies.kalshi_maker import CASH_SPREAD, verdict, wcluster_t

EXPERIMENT = 'polymarket-favourite-taker'
STUDY = 'polymarket_favourite'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
DAY = 86400
MAX_ENTRY_WAIT = 6 * 3600
SLIPPAGE = 0.01
FEE_RATE = 0.07
MAX_PRICE = 0.99
UNIVERSE = ('2025-01-01', '2026-10-15')


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f, g = exp.fixed, exp.grid
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'min_prices': list(g['min_price']),
            'leads': [int(x) for x in g['lead_days']], 'per': int(f['markets_per_month']), 'seed': int(f['seed']),
            'min_trades': int(f['min_trades']), 'min_events': int(f['min_events'])}


def _epoch(day: str, end: bool = False) -> int:
    return int((pd.Timestamp(day, tz='UTC') + pd.Timedelta(days=1 if end else 0)).timestamp())


def months() -> list[str]:
    return [str(p) for p in pd.period_range(UNIVERSE[0][:7], UNIVERSE[1][:7], freq='M')]


def drawn(cfg: dict) -> pd.DataFrame:
    df = tape.resolved()
    df = df[(df['closed_ts'] >= _epoch(UNIVERSE[0])) & (df['closed_ts'] < _epoch(UNIVERSE[1], end=True))
            & (df['volume'] >= 10000)]
    return tape.draw(df, months(), cfg['per'], cfg['seed'])


def first_print(m: dict, lead: int) -> dict | None:
    """The first taker print at or after endDate - lead, within 6 hours and before the close."""
    at = m['end_ts'] - lead * DAY
    if m['closed_ts'] <= at or (m.get('start_ts') and m['end_ts'] - m['start_ts'] <= lead * DAY):
        return None
    t = tape.taker_trades(m['cid'], at, min(at + MAX_ENTRY_WAIT, m['closed_ts']) - 1)
    if t is None or t.empty:
        return None
    r = t.iloc[0]
    return {'cid': m['cid'], 'event_id': m['event_id'], 'lead': lead, 'ts': int(r['ts']),
            'outcome': int(r['outcome']), 'price': float(r['price']), 'winner': int(m['winner']),
            'closed_ts': int(m['closed_ts']), 'fee_type': m['fee_type'] or 'none',
            'own_fee_rate': m['fee_rate'] if m['fees_enabled'] else 0.0}


def build(window: tuple[str, str], cfg: dict, workers: int = 8) -> tuple[pd.DataFrame, dict]:
    ms = drawn(cfg).to_dict('records')
    jobs = [(m, lead) for lead in cfg['leads'] for m in ms]
    with ThreadPoolExecutor(workers) as ex:
        prints = [p for p in ex.map(lambda j: first_print(*j), jobs) if p]
    df = pd.DataFrame(prints)
    lo, hi = _epoch(window[0]), _epoch(window[1], end=True)
    used = df[(df['ts'] >= lo) & (df['ts'] < hi)].reset_index(drop=True) if len(df) else df
    sample = {'window': list(window), 'markets_drawn': len(ms), 'prints': len(df), 'prints_used': len(used)}
    return used, sample


def trades(prints: pd.DataFrame, min_price: float, lead: int, slippage: float = SLIPPAGE,
           own_fee: bool = False) -> pd.DataFrame:
    p = prints[prints['lead'] == lead] if len(prints) else prints
    if p.empty:
        return p
    yes = p['price'] >= min_price
    no = (1 - p['price']) >= min_price
    p = p[yes | no].copy()
    yes = p['price'] >= min_price
    p['fav'] = np.where(yes, p['outcome'], 1 - p['outcome'])
    p['px'] = np.where(yes, p['price'], 1 - p['price'])
    p = p[p['px'] + slippage <= MAX_PRICE + 1e-9]
    rate = p['own_fee_rate'] if own_fee else FEE_RATE
    p['win'] = (p['fav'] == p['winner']).astype(float)
    p['entry'] = p['px'] + slippage
    p['pnl'] = p['win'] - p['entry'] - rate * p['px'] * (1 - p['px'])
    p['hold_years'] = np.maximum(3600, p['closed_ts'] - p['ts']) / (365 * DAY)
    p['date'] = pd.to_datetime(p['ts'], unit='s', utc=True).dt.strftime('%Y-%m-%d')
    return p


def stats(tr: pd.DataFrame, row: dict) -> dict:
    out = dict(row) | {'trades': len(tr), 'events': int(tr['event_id'].nunique()) if len(tr) else 0}
    if len(tr) < 2:
        return out
    x, w = tr['pnl'].to_numpy(), np.ones(len(tr))
    cap = float((tr['entry'] * tr['hold_years']).sum())
    out.update({'mean_pnl': float(x.mean()), 't_event': wcluster_t(x, w, tr['event_id']),
                't_date': wcluster_t(x, w, tr['date']), 'win_rate': float(tr['win'].mean()),
                'mean_entry': float(tr['entry'].mean()), 'mean_hold_days': float(tr['hold_years'].mean() * 365),
                'roc_ann': float(x.sum() / cap) if cap > 0 else None})
    return out


def rule(prints: pd.DataFrame, mp: float, lead: int, **kw) -> dict:
    return stats(trades(prints, mp, lead, **kw), {'min_price': mp, 'lead_days': lead})


def select(grid: list[dict], cfg: dict) -> dict | None:
    ok = [g for g in grid if g['trades'] >= cfg['min_trades'] and g['events'] >= cfg['min_events']
          and isinstance(g.get('t_event'), float) and math.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def evaluate(prints: pd.DataFrame, cfg: dict) -> dict:
    cells = [(mp, ld) for mp in cfg['min_prices'] for ld in cfg['leads']]
    by_type, by_year = [], []
    for mp, ld in cells:
        tr = trades(prints, mp, ld)
        for k, g in (tr.groupby('fee_type') if len(tr) else []):
            if len(g) >= 30:
                by_type.append(stats(g, {'min_price': mp, 'lead_days': ld, 'fee_type': k}))
        for k, g in (tr.groupby(tr['date'].str[:4]) if len(tr) else []):
            by_year.append(stats(g, {'min_price': mp, 'lead_days': ld, 'year': k}))
    return {'grid': [rule(prints, mp, ld) for mp, ld in cells],
            'own_fee': [rule(prints, mp, ld, own_fee=True) for mp, ld in cells],
            'no_slippage': [rule(prints, mp, ld, slippage=0.0) for mp, ld in cells],
            'by_fee_type': by_type, 'by_year': by_year}


def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'min_price': g['min_price'], 'lead_days': g['lead_days']},
                             'start': window[0], 'end': window[1], 'trades': g['trades'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'roc_ann': g.get('roc_ann')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    prints, sample = build(tuple(cfg['dev']), cfg)
    ev = evaluate(prints, cfg)
    append_trials(ev['grid'], cfg['dev'], at, {'prints': prints, 'sample': sample}, provenance)
    sel = select(ev['grid'], cfg)
    reason = 'Development window only; the holdout has not been looked at. ' + (
        f"Dev-selected rule: favourite >= {sel['min_price']:.2f}, {sel['lead_days']} day(s) before the scheduled end, "
        f"{sel['trades']} trades / {sel['events']} events, {100 * sel['mean_pnl']:+.2f}c per contract, event t "
        f"{sel['t_event']:.2f}, date t {sel['t_date']:.2f}." if sel else
        'FAIL on dev: no rule reached the minimum trades and events.')
    return {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample},
            'rules': {**ev, 'selected': sel}, 'summary': {'verdict_reason': reason}, 'holdout': None,
            'verdict': None if sel else 'no edge'}


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    sel = (res.get('rules') or {}).get('selected')
    if not sel:
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    prints, sample = build(tuple(cfg['holdout']), cfg)
    hold = rule(prints, sel['min_price'], sel['lead_days'])
    append_trials([hold], cfg['holdout'], at, {'prints': prints, 'sample': sample}, provenance)
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD,
                      'cash_reason': cash_err, 'diagnostics': evaluate(prints, cfg)}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why.replace('stressed fee and haircut', 'stressed fee and slippage') + (
        ' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


# ---------------------------------------------------------------- report

HEAD = ['| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |',
        '|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']


def _row(g: dict) -> str:
    sl = g.get('fee_type') or g.get('year') or ''
    head = f"| {g['min_price']:.2f} | {g['lead_days']}d | {sl} | {g['trades']} | {g['events']} |"
    if 'mean_pnl' not in g:
        return head + ' — | — | — | — | — | — | — |'
    roc = '—' if g.get('roc_ann') is None else f"{g['roc_ann']:+.1%}"
    return head + (f" {100 * g['mean_pnl']:+.2f}c | {g['t_event']:.2f} | {g['t_date']:.2f} | {g['win_rate']:.1%} | "
                   f"{g['mean_entry']:.3f} | {g['mean_hold_days']:.1f} | {roc} |")


def _table(title: str, rows: list[dict]) -> list[str]:
    return ['', f'## {title}', '', *HEAD, *[_row(g) for g in rows]]


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    r = res['rules']
    lines = ['# Buying the late favourite on Polymarket', '', f"**{res['summary']['verdict_reason']}**", '',
             f"Data: {d['markets_drawn']} drawn markets (300 per resolution month, 2025-01..2026-10-15); dev window "
             f"{d['window'][0]}..{d['window'][1]}: {d['prints_used']} entry prints.", '',
             'Costs: the print price + 1c slippage and a stressed taker fee 0.07 x P(1-P) on every market. Capital is '
             'locked from entry to the close.']
    lines += _table('Rules on the development window (every row is a trial)', r['grid'])
    lines += _table("With each market's own recorded fee (diagnostic)", r['own_fee'])
    lines += _table('Without slippage (diagnostic)', r['no_slippage'])
    lines += _table('By fee type (dev, diagnostic)', r['by_fee_type'])
    lines += _table('By year (dev, diagnostic)', r['by_year'])
    h = res.get('holdout')
    if h:
        hd = res['sample']['holdout']
        cash = '—' if h['cash_rate'] is None else f"{h['cash_rate']:.2%}, cash bar {h['cash_bar']:.2%}"
        lines += ['', '## Holdout (one look)', '',
                  f"Window {hd['window'][0]}..{hd['window'][1]}: {hd['prints_used']} entry prints. "
                  f"Mean 13-week T-bill {cash}.", '', *HEAD, _row(h['selected'])]
        lines += _table('Every rule on the holdout (diagnostic, not trials)', h['diagnostics']['grid'])
    lines += ['', '## Caveats', '',
              '- The entry print is a past taker fill, not a quote we could have hit; 1c slippage stands in for the spread.',
              '- Polymarket pays no interest on positions, so locked capital earns nothing until the close.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.polymarket_favourite')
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

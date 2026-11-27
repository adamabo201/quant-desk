"""The maker side of Polymarket taker fills under the 2026 fee rebate (ADR 0026; Snowberg & Wolfers 2010).

    python -m lab.research.studies.polymarket_maker              # development window only (appends the 12 trials)
    python -m lab.research.studies.polymarket_maker --holdout    # the one holdout look of the dev-selected rule
                                                        # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/polymarket-maker-rebate.toml`` (pre-registered 2026-10-24). Data only: no key, no order.

* Draw: closed binary markets with volume >= $10k resolved (closedTime) 2026-04..2026-10-15, 100 per month and
  segment (crypto, sports, other by gamma ``feeType``), seeded, before any trade is read (``polymarket_tape.draw``).
* Fills: each drawn market's taker fills over [endDate - 7 days, min(endDate, closedTime)). Windows split on the
  fill's time.
* Maker side: opposite the taker. A taker who bought outcome o at p left the maker long the other outcome at 1 - p; a
  taker who sold o at p left the maker long o at p. The taker price is the price of what the taker acquired.
* P&L per $1 contract: maker wins (1/0) - maker price - maker fee (0 when ``takerOnly``) - 1c haircut + rebate, where
  rebate = 0.5 x rebateRate x feeRate x p x (1 - p) on fee-enabled markets. Weight min(size, 100) shares.
* Rules: max taker price {0.10, 0.20, 0.35, 1.00} x segment; dev-selected rule (highest event-clustered t with
  >= 1000 fills and >= 100 events) gets one look. Bar as kalshi_maker's ``verdict``.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.research.studies import polymarket_tape as tape
from lab.research.studies.kalshi_maker import CASH_SPREAD, select, verdict, wcluster_t

EXPERIMENT = 'polymarket-maker-rebate'
STUDY = 'polymarket_maker'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
DAY = 86400
WINDOW_DAYS = 7
MONTHS = ['2026-04', '2026-05', '2026-06', '2026-07', '2026-08', '2026-09', '2026-10']
UNIVERSE = ('2026-04-01', '2026-10-15')


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f, g = exp.fixed, exp.grid
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'bands': list(g['max_taker_price']),
            'segments': list(g['segment']), 'per': int(f['markets_per_stratum']), 'seed': int(f['seed']),
            'haircut': float(f['haircut']), 'min_fills': int(f['min_fills']), 'min_events': int(f['min_events'])}


def _epoch(day: str, end: bool = False) -> int:
    return int((pd.Timestamp(day, tz='UTC') + pd.Timedelta(days=1 if end else 0)).timestamp())


def segment(fee_type: str) -> str:
    return 'crypto' if fee_type.startswith('crypto') else 'sports' if fee_type.startswith('sports') else 'other'


def drawn(cfg: dict) -> pd.DataFrame:
    df = tape.resolved()
    df = df[(df['closed_ts'] >= _epoch(UNIVERSE[0])) & (df['closed_ts'] < _epoch(UNIVERSE[1], end=True))
            & (df['volume'] >= 10000)].copy()
    df['segment'] = df['fee_type'].map(segment)
    return tape.draw(df, MONTHS, cfg['per'], cfg['seed'], strata='segment')


def market_fills(m: dict) -> pd.DataFrame | None:
    lo, hi = m['end_ts'] - WINDOW_DAYS * DAY, min(m['end_ts'], m['closed_ts']) - 1
    t = tape.taker_trades(m['cid'], lo, hi)
    if t is None or t.empty:
        return t
    t = t[(t['price'] > 0) & (t['price'] < 1)].copy()
    buy = t['side'] > 0
    t['taker_price'] = np.where(buy, t['price'], 1 - t['price'])
    t['maker_price'] = 1 - t['taker_price']
    maker_outcome = np.where(buy, 1 - t['outcome'], t['outcome'])
    t['maker_wins'] = (maker_outcome == m['winner']).astype(float)
    fee = (m['fee_rate'] * t['price'] * (1 - t['price'])) if m['fees_enabled'] else 0.0 * t['price']
    t['rebate_full'] = m['rebate_rate'] * fee
    t['maker_fee'] = 0.0 if m['taker_only'] else fee
    t['w'] = np.minimum(t['size'], 100.0)
    t['hold_days'] = np.maximum(3600, m['closed_ts'] - t['ts']) / DAY
    t['date'] = pd.to_datetime(t['ts'], unit='s', utc=True).dt.strftime('%Y-%m-%d')
    for k in ('cid', 'event_id', 'segment', 'fee_type'):
        t[k] = m[k]
    return t


def build(window: tuple[str, str], cfg: dict, workers: int = 8) -> tuple[pd.DataFrame, dict]:
    ms = drawn(cfg).to_dict('records')
    with ThreadPoolExecutor(workers) as ex:
        parts = list(ex.map(market_fills, ms))
    unread = sum(p is None for p in parts)
    df = pd.concat([p for p in parts if p is not None and len(p)], ignore_index=True)
    lo, hi = _epoch(window[0]), _epoch(window[1], end=True)
    used = df[(df['ts'] >= lo) & (df['ts'] < hi)].reset_index(drop=True)
    sample = {'window': list(window), 'markets_drawn': len(ms), 'markets_unreadable': unread,
              'fills_read': len(df), 'fills_used': len(used), 'markets': int(used['cid'].nunique()),
              'events': int(used['event_id'].nunique()),
              'by_segment': {s: int((used['segment'] == s).sum()) for s in cfg['segments']}}
    return used, sample


def pnl(df: pd.DataFrame, haircut: float, rebate_share: float = 0.5) -> np.ndarray:
    return (df['maker_wins'] - df['maker_price'] - df['maker_fee'] - haircut + rebate_share * df['rebate_full']).to_numpy()


def rule_stats(df: pd.DataFrame, band: float, seg: str | None, haircut: float, rebate_share: float = 0.5) -> dict:
    r = df[(df['taker_price'] <= band + 1e-9) & ((df['segment'] == seg) if seg else True)]
    out = {'max_taker_price': band, 'segment': seg or 'all', 'fills': len(r), 'events': int(r['event_id'].nunique())}
    if len(r) < 2:
        return out
    x, w = pnl(r, haircut, rebate_share), r['w'].to_numpy()
    cap = (w * r['maker_price'].to_numpy() * r['hold_days'].to_numpy()).sum()
    out.update({'contracts': float(w.sum()), 'mean_pnl': float((w * x).sum() / w.sum()),
                't_event': wcluster_t(x, w, r['event_id']), 't_date': wcluster_t(x, w, r['date']),
                'maker_win_rate': float((w * r['maker_wins']).sum() / w.sum()),
                'mean_maker_price': float((w * r['maker_price']).sum() / w.sum()),
                'mean_rebate': float(rebate_share * (w * r['rebate_full']).sum() / w.sum()),
                'mean_hold_days': float((w * r['hold_days']).sum() / w.sum()),
                'roc_ann': float((w * x).sum() / cap * 365) if cap > 0 else None})
    return out


def by_fee_type(df: pd.DataFrame, band: float, haircut: float) -> list[dict]:
    out = []
    for c, r in df[df['taker_price'] <= band + 1e-9].groupby('fee_type'):
        if len(r) >= 50:
            out.append(rule_stats(r, band, None, haircut) | {'fee_type': c or 'none'})
    return sorted(out, key=lambda r: -r['fills'])


def evaluate(df: pd.DataFrame, cfg: dict) -> dict:
    cells = [(b, s) for b in cfg['bands'] for s in cfg['segments']]
    return {'grid': [rule_stats(df, b, s, cfg['haircut']) for b, s in cells],
            'no_haircut': [rule_stats(df, b, s, 0.0) for b, s in cells],
            'full_rebate': [rule_stats(df, b, s, cfg['haircut'], 1.0) for b, s in cells],
            'no_rebate': [rule_stats(df, b, s, cfg['haircut'], 0.0) for b, s in cells],
            'by_fee_type_all_prices': by_fee_type(df, 1.0, cfg['haircut'])}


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
    ev = evaluate(df, cfg)
    append_trials(ev['grid'], cfg['dev'], at, {'fills': df, 'sample': sample}, provenance)
    sel = select(ev['grid'], cfg['min_fills'], cfg['min_events'])
    reason = 'Development window only; the holdout has not been looked at. ' + (
        f"Dev-selected rule: taker price <= {sel['max_taker_price']:.2f}, {sel['segment']}, {sel['fills']} fills / "
        f"{sel['events']} events, {100 * sel['mean_pnl']:+.2f}c per contract, event t {sel['t_event']:.2f}, "
        f"date t {sel['t_date']:.2f}." if sel else 'FAIL on dev: no rule reached the minimum fills and events.')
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
    df, sample = build(tuple(cfg['holdout']), cfg)
    hold = rule_stats(df, sel['max_taker_price'], sel['segment'], cfg['haircut'])
    append_trials([hold], cfg['holdout'], at, {'fills': df, 'sample': sample}, provenance)
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD,
                      'cash_reason': cash_err, 'diagnostics': evaluate(df, cfg)}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


# ---------------------------------------------------------------- report

HEAD = ['| taker price <= | segment | fills | events | maker P&L/contract | t (event) | t (date) | maker win | maker price | rebate | ann. RoC |',
        '|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']


def _row(g: dict) -> str:
    label = g.get('fee_type', g['segment'])
    if 'mean_pnl' not in g:
        return f"| {g['max_taker_price']:.2f} | {label} | {g['fills']} | {g['events']} | — | — | — | — | — | — | — |"
    roc = '—' if g.get('roc_ann') is None else f"{g['roc_ann']:+.1%}"
    return (f"| {g['max_taker_price']:.2f} | {label} | {g['fills']} | {g['events']} | {100 * g['mean_pnl']:+.2f}c | "
            f"{g['t_event']:.2f} | {g['t_date']:.2f} | {g['maker_win_rate']:.1%} | {g['mean_maker_price']:.3f} | "
            f"{100 * g['mean_rebate']:.3f}c | {roc} |")


def _table(title: str, rows: list[dict]) -> list[str]:
    return ['', f'## {title}', '', *HEAD, *[_row(g) for g in rows]]


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    r = res['rules']
    lines = ['# Polymarket maker side under the 2026 fee rebate', '', f"**{res['summary']['verdict_reason']}**", '',
             f"Data: {d['markets_drawn']} drawn markets (100 per resolution month and segment, 2026-04..2026-10-15; "
             f"{d['markets_unreadable']} unreadable); dev window {d['window'][0]}..{d['window'][1]}: "
             f"{d['fills_used']} taker fills within 7 days of the scheduled end, {d['markets']} markets, "
             f"{d['events']} events.", '',
             'Costs: the maker side price, the maker fee (0 on every taker-only market), a 1c queue haircut, plus half of '
             "the market's published rebate share of the taker fee. Weight min(size, 100). Capital is locked to the close."]
    lines += _table('Rules on the development window (every row is a trial)', r['grid'])
    lines += _table('Without the 1c haircut (diagnostic)', r['no_haircut'])
    lines += _table('With the full rebate (diagnostic)', r['full_rebate'])
    lines += _table('With no rebate (diagnostic)', r['no_rebate'])
    lines += _table('By fee type, every taker price, with haircut (dev, diagnostic)', r['by_fee_type_all_prices'])
    h = res.get('holdout')
    if h:
        hd = res['sample']['holdout']
        cash = '—' if h['cash_rate'] is None else f"{h['cash_rate']:.2%}, cash bar {h['cash_bar']:.2%}"
        lines += ['', '## Holdout (one look)', '',
                  f"Window {hd['window'][0]}..{hd['window'][1]}: {hd['fills_used']} fills, {hd['events']} events. "
                  f"Mean 13-week T-bill {cash}.", '', *HEAD, _row(h['selected'])]
        lines += _table('Every rule on the holdout (diagnostic, not trials)', h['diagnostics']['grid'])
    lines += ['', '## Caveats', '',
              '- Population maker return: the tape shows what resting orders earned on average. A new maker joins the '
              'back of the queue and is filled more often when price moves through it; the 1c haircut stands in for that.',
              "- The rebate is pro rata among a market's makers; half the published share is counted.",
              '- Liquidity rewards for resting quotes are not counted. Polymarket pays no interest on positions, so the '
              'cash comparison is not conservative here the way it is on Kalshi.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.polymarket_maker')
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

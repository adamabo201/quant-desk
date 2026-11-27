"""Long-horizon favourite underpricing on Kalshi (Page & Clemen 2013), on the prediction-market-analysis archive.

    python -m lab.research.studies.kalshi_long_horizon              # development window only (appends the 9 trials)
    python -m lab.research.studies.kalshi_long_horizon --holdout    # the one holdout look of the dev-selected rule
                                                          # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/kalshi-long-horizon-favourite.toml`` (pre-registered, issue #87).

* Markets: the archive's finalized binary markets (``lab.research.studies.pma_archive``) with result yes/no and volume > 0,
  not KXMVE combos, from series whose Kalshi frequency is not hourly, daily or fifteen_min. Each market's scheduled
  expiry (``expected_expiration_time``, set at listing) comes from Kalshi's public ``/historical/markets?tickers=``.
  The windows split on the scheduled expiry, never on ``close_time``: a market that closes early has its resolution
  time as ``close_time``, so anchoring on it would leak the outcome.
* Decision at t = scheduled expiry - H. The market must be open at t (``open_time <= t < close_time``); whether it
  later closed early is not used.
* Prices come only from trades stamped at or before t, within 72 hours: the last trade's yes price picks the
  favourite (YES above 50c, NO below), and the entry is that side's price on the latest trade whose taker bought
  it, plus 1c. Fee: ``ceil(0.07 P (1-P))`` to the cent for one contract (``lab.predmarkets.event_match.stressed_fee``).
* Rules: horizon H in {7, 30, 90} days x minimum favourite price x in {0.60, 0.75, 0.90}; one trade per market.
  Every rule is appended to ``results/trials.jsonl``. The dev-selected rule (highest event-clustered t with >= 100
  trades and >= 30 events) gets one holdout look.
* Bar (fixed in advance): holdout net > 0 per contract, >= 50 independent events, event- and date-clustered t >= 2.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import registry
from lab.predmarkets import kalshi
from lab.predmarkets.event_match import stressed_fee
from lab.research.studies import pma_archive as pma
from lab.research.studies.kalshi_weather import cluster_t

EXPERIMENT = 'kalshi-long-horizon-favourite'
STUDY = 'kalshi_long_horizon'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
EXCLUDED_FREQ = {'hourly', 'daily', 'fifteen_min'}
STALE = 0.01
MAX_PRICE = 0.99
BATCH = 100
DAY = 86400


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'horizons': list(exp.grid['horizon_days']),
            'thresholds': list(exp.grid['min_favourite_price']), 'lookback_s': int(exp.fixed['lookback_hours']) * 3600,
            'min_trades': int(exp.fixed['min_trades']), 'min_events': int(exp.fixed['min_events'])}


def _utc(day: str) -> pd.Timestamp:
    return pd.Timestamp(day, tz='UTC')


# ---------------------------------------------------------------- universe

def candidates(markets: pd.DataFrame, freq: dict[str, str | None], close_before: str) -> pd.DataFrame:
    """Markets that can enter the study, from facts known when they were listed (series, frequency) plus the
    settlement fields every study needs (status, result). ``close_before`` only bounds the expiry lookup."""
    m = markets.copy()
    m['series'] = m['event_ticker'].str.split('-').str[0]
    keep = ((m['status'] == 'finalized') & m['result'].isin(['yes', 'no']) & (m['volume'] > 0)
            & ~m['series'].str.startswith('KXMVE') & ~m['series'].map(freq).isin(EXCLUDED_FREQ)
            & (m['close_time'] < _utc(close_before)))
    return m.loc[keep].reset_index(drop=True)


def scheduled_expiry(tickers: list[str], refresh: bool = False) -> dict[str, dict]:
    """``expected_expiration_time`` (and listing fields) per ticker from /historical/markets, cached on disk."""
    path = kalshi.ensure_cache() / 'pma_expiry.json'
    cache: dict[str, dict] = {} if refresh else (kalshi._read_cache(path) or {})
    todo = [t for t in dict.fromkeys(tickers) if t not in cache]
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        got = kalshi.get('/historical/markets', {'tickers': ','.join(batch), 'limit': BATCH}).get('markets') or []
        for m in got:
            cache[m['ticker']] = {k: m.get(k) for k in ('expected_expiration_time', 'open_time', 'close_time',
                                                        'can_close_early')}
        for t in batch:
            cache.setdefault(t, {'expected_expiration_time': None})
        if (i // BATCH) % 50 == 49:
            kalshi._write_cache(path, cache)
            print(f'expiry lookup: {i + len(batch)}/{len(todo)}', flush=True)
    if todo:
        kalshi._write_cache(path, cache)
    return {t: cache[t] for t in tickers if t in cache}


def parse_expiry(tickers: pd.Series, expiry: dict[str, dict]) -> pd.Series:
    """Scheduled expiry per ticker. ISO 8601 is parsed per value, so fractional seconds (``...14:00:00.57Z``) parse
    whatever format the first value has; NaT only for an absent or malformed expiry (counted as missing by ``build``)."""
    raw = tickers.map(lambda t: (expiry.get(t) or {}).get('expected_expiration_time'))
    return pd.to_datetime(raw, utc=True, format='ISO8601', errors='coerce')


def with_expiry(cand: pd.DataFrame, expiry: dict[str, dict], window: tuple[str, str]) -> pd.DataFrame:
    """Candidates whose scheduled expiry falls in ``window`` (inclusive dates, UTC)."""
    out = cand.assign(sched=parse_expiry(cand['ticker'], expiry)).dropna(subset=['sched'])
    lo, hi = _utc(window[0]), _utc(window[1]) + pd.Timedelta(days=1)
    return out[(out['sched'] >= lo) & (out['sched'] < hi)].reset_index(drop=True)


# ---------------------------------------------------------------- observations

NS = 1_000_000_000


def _nanos(s: pd.Series) -> np.ndarray:
    """Unix nanoseconds at full precision, whatever the datetime unit (pandas 3 keeps s/ms/us/ns as parsed).
    Comparisons are made in nanoseconds: flooring to seconds would let a trade up to 0.999 s after t count as
    at or before t."""
    d = pd.to_datetime(s, utc=True)
    return ((d - pd.Timestamp(0, tz='UTC')) // pd.Timedelta(nanoseconds=1)).to_numpy(dtype='int64')


def observations(mk: pd.DataFrame, trades: pd.DataFrame, horizons: list[int], lookback_s: int) -> pd.DataFrame:
    """One row per (market, horizon) where the market was open at t and traded in the lookback before t.

    Only trades with ``created_time <= t`` are read for a row; the outcome is attached as ``fav_wins``."""
    tt = trades.assign(ts=_nanos(trades['created_time']))
    by = {k: g for k, g in tt.groupby('ticker', sort=False)}
    opens, closes, scheds = _nanos(mk['open_time']), _nanos(mk['close_time']), _nanos(mk['sched'])
    lookback = lookback_s * NS
    rows = []
    for i, m in enumerate(mk.itertuples(index=False)):
        g = by.get(m.ticker)
        if g is None:
            continue
        ts, yes = g['ts'].to_numpy(), g['yes_price'].to_numpy(dtype=float)
        taker = g['taker_side'].to_numpy()
        for h in horizons:
            t = scheds[i] - h * DAY * NS
            if not (opens[i] <= t < closes[i]):
                continue
            end = int(np.searchsorted(ts, t, side='right'))  # trades at or before t
            start = int(np.searchsorted(ts, t - lookback, side='right'))
            if end <= start:
                continue
            ref = yes[end - 1]
            if ref == 50:
                continue
            fav = 'yes' if ref > 50 else 'no'
            hits = np.nonzero(taker[start:end] == fav)[0]
            if not len(hits):
                continue
            j = start + hits[-1]
            raw = (yes[j] if fav == 'yes' else 100 - yes[j]) / 100
            rows.append({'ticker': m.ticker, 'event': m.event_ticker, 'series': m.series, 'horizon': h, 't': int(t // NS),
                         'date': str(m.sched.date()), 'ref': ref / 100, 'fav': fav, 'raw': raw,
                         'age_h': round((t - ts[j]) / NS / 3600, 2), 'fav_wins': int(m.result == fav)})
    return pd.DataFrame(rows)


def rule_trades(obs: pd.DataFrame, horizon: int, x: float) -> pd.DataFrame:
    d = obs[(obs['horizon'] == horizon) & (obs['raw'] >= x - 1e-9)].copy()
    d['price'] = (d['raw'] + STALE).round(2)
    d = d[d['price'] <= MAX_PRICE]
    d['fee'] = d['price'].map(stressed_fee)
    d['pnl'] = d['fav_wins'] - d['price'] - d['fee']
    return d


def rule_stats(obs: pd.DataFrame, horizon: int, x: float) -> dict:
    d = rule_trades(obs, horizon, x)
    out = {'horizon_days': horizon, 'min_favourite_price': x, 'trades': len(d), 'events': int(d['event'].nunique()),
           'series': int(d['series'].nunique())}
    if len(d) < 2:
        return out
    out.update({
        'mean_pnl': round(float(d['pnl'].mean()), 5), 't_event': round(cluster_t(d['pnl'], d['event']), 3),
        't_date': round(cluster_t(d['pnl'], d['date']), 3), 'hit_rate': round(float(d['fav_wins'].mean()), 4),
        'mean_price': round(float(d['price'].mean()), 4), 'mean_fee': round(float(d['fee'].mean()), 4),
        'roc_ann': round(float((d['pnl'] / d['price']).mean() * 365 / horizon), 4),
        'median_quote_age_h': round(float(d['age_h'].median()), 2),
    })
    return out


def select(grid: list[dict], min_trades: int, min_events: int) -> dict | None:
    ok = [g for g in grid if g['trades'] >= min_trades and g['events'] >= min_events and g.get('t_event') is not None
          and np.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def calibration(obs: pd.DataFrame) -> list[dict]:
    """Reference price vs the YES rate per horizon (diagnostic, not a trial)."""
    out = []
    edges = np.linspace(0, 1, 11)
    yes = np.where(obs['fav'] == 'yes', obs['fav_wins'], 1 - obs['fav_wins'])
    o = obs.assign(yes=yes, bucket=pd.cut(obs['ref'], edges, include_lowest=True))
    for (h, b), g in o.groupby(['horizon', 'bucket'], observed=True):
        out.append({'horizon_days': int(h), 'bucket': str(b), 'n': len(g), 'events': int(g['event'].nunique()),
                    'mean_ref': round(float(g['ref'].mean()), 4), 'yes_rate': round(float(g['yes'].mean()), 4)})
    return out


def verdict(hold: dict, cfg: dict) -> tuple[str, str]:
    if hold.get('events', 0) < 50:
        return 'inconclusive', f"The selected rule traded only {hold.get('events', 0)} independent holdout events (needs 50)."
    if hold.get('mean_pnl', 0) > 0 and hold.get('t_event', 0) >= 2 and hold.get('t_date', 0) >= 2:
        return 'edge', 'The dev-selected rule is profitable on the holdout after stressed costs with clustered t >= 2.'
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after stressed costs.'


# ---------------------------------------------------------------- run

def build(window: tuple[str, str], cfg: dict) -> tuple[pd.DataFrame, dict]:
    series_freq = {s['ticker']: s.get('frequency') for s in kalshi.all_series()}
    markets = pma.markets(['ticker', 'event_ticker', 'status', 'result', 'volume', 'open_time', 'close_time'])
    close_before = str((_utc(window[1]) + pd.Timedelta(days=32)).date())
    cand = candidates(markets, series_freq, close_before)
    cand = cand[cand['close_time'] >= _utc(window[0]) - pd.Timedelta(days=366)]
    expiry = scheduled_expiry(cand['ticker'].tolist())
    mk = with_expiry(cand, expiry, window)
    trades = pma.trades(mk['ticker'].tolist(), columns=['ticker', 'created_time', 'yes_price', 'taker_side'])
    obs = observations(mk, trades, cfg['horizons'], cfg['lookback_s'])
    sample = {'window': list(window), 'candidates': len(cand), 'in_window': len(mk),
              'expiry_missing': int(parse_expiry(cand['ticker'], expiry).isna().sum()),  # absent or unparsable
              'events': int(mk['event_ticker'].nunique()), 'series': int(mk['series'].nunique()),
              'trades_read': len(trades), 'observations': len(obs),
              'observations_by_horizon': {int(k): int(v) for k, v in obs['horizon'].value_counts().items()}
              if len(obs) else {}}
    return obs, sample


def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'horizon_days': g['horizon_days'],
                                        'min_favourite_price': g['min_favourite_price']},
                             'start': window[0], 'end': window[1], 'trades': g['trades'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'hit_rate': g.get('hit_rate')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    obs, sample = build(tuple(cfg['dev']), cfg)
    grid = [rule_stats(obs, h, x) for h in cfg['horizons'] for x in cfg['thresholds']]
    append_trials(grid, cfg['dev'], at, {'observations': obs, 'sample': sample, 'pma': pma.manifest().get('archive'),
                                         'pma_data_version': pma.PMA_DATA_VERSION}, provenance)
    sel = select(grid, cfg['min_trades'], cfg['min_events'])
    return {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'pma': pma.manifest().get('archive'),
            'pma_data_version': pma.PMA_DATA_VERSION, 'sample': {'dev': sample},
            'rules': {'grid': grid, 'selected': sel}, 'calibration_dev': calibration(obs) if len(obs) else [],
            'summary': {'verdict_reason': (
                'Development window only; the holdout has not been looked at. ' +
                (f"Dev-selected rule: H={sel['horizon_days']}d, favourite >= {sel['min_favourite_price']:.2f}, "
                 f"{sel['trades']} trades / {sel['events']} events, {100 * sel['mean_pnl']:+.2f}c per contract, "
                 f"event t {sel['t_event']:.2f}, date t {sel['t_date']:.2f}." if sel else
                 'No rule reached the minimum trades and events on dev.'))},
            'holdout': None}


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    sel = (res.get('rules') or {}).get('selected')
    if not sel:
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    obs, sample = build(tuple(cfg['holdout']), cfg)
    hold = rule_stats(obs, sel['horizon_days'], sel['min_favourite_price'])
    v, why = verdict(hold, cfg)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'pma_data_version': pma.PMA_DATA_VERSION}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    lines = ['# Kalshi long-horizon favourite underpricing (Page & Clemen 2013)', '',
             f"**{res['summary']['verdict_reason']}**", '',
             f"Data: prediction-market-analysis archive (PMA_DATA_VERSION {res['pma_data_version']}, ETag "
             f"{(res.get('pma') or {}).get('etag')}), scheduled expiries from Kalshi /historical/markets. Dev window "
             f"(scheduled expiry) {d['window'][0]}..{d['window'][1]}: {d['in_window']} markets, {d['events']} events, "
             f"{d['series']} series ({d['expiry_missing']} candidates without an expiry from the API were dropped); "
             f"{d['observations']} market-horizon observations {d['observations_by_horizon']}.", '',
             'Costs: entry at the favourite side\'s last taker price within 72 h before t, + 1c, and the taker fee '
             'ceil(0.07 P (1-P)) to the cent for one contract. P&L per contract.', '',
             '## Rules on the development window (every row is a trial)', '',
             '| H (days) | favourite >= | trades | events | P&L/contract | t (event) | t (date) | hit | mean price | ann. RoC |',
             '|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for g in res['rules']['grid']:
        if 'mean_pnl' not in g:
            lines.append(f"| {g['horizon_days']} | {g['min_favourite_price']:.2f} | {g['trades']} | {g['events']} | — | — | — | — | — | — |")
            continue
        lines.append(f"| {g['horizon_days']} | {g['min_favourite_price']:.2f} | {g['trades']} | {g['events']} | "
                     f"{100 * g['mean_pnl']:+.2f}c | {g['t_event']:.2f} | {g['t_date']:.2f} | {g['hit_rate']:.1%} | "
                     f"{g['mean_price']:.2f} | {g['roc_ann']:+.1%} |")
    lines += ['', '## Calibration on the development window (reference price vs YES rate; diagnostic)', '',
              '| H (days) | bucket | n | events | mean price | YES rate |', '|---:|---|---:|---:|---:|---:|']
    for c in res['calibration_dev']:
        lines.append(f"| {c['horizon_days']} | {c['bucket']} | {c['n']} | {c['events']} | {c['mean_ref']:.3f} | "
                     f"{c['yes_rate']:.3f} |")
    if res.get('holdout'):
        h = res['holdout']['selected']
        lines += ['', '## Holdout (one look)', '', json.dumps(h)]
    lines += ['', '## Caveats', '',
              '- Trade prices, not quotes: the entry is the latest price a taker actually paid for the favourite side '
              'within 72 h before t, plus 1c; a stale print can differ from the book at t.',
              '- Fees use today\'s taker formula at 1 contract, rounded up to the cent; Kalshi charged differently in '
              '2021-2023. Capital is locked for H days; Kalshi\'s interest on positions is ignored.',
              '- Markets within an event (strike ladders) are dependent: t is event-clustered and date-clustered.',
              '- Series frequency comes from today\'s /series list; series missing from it are kept.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.kalshi_long_horizon')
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
        if prev.get('rules'):  # an earlier dev run (e.g. before a bug fix) stays on record; its trials stay appended
            res['previous_dev_runs'] = [*(prev.get('previous_dev_runs') or []),
                                        {k: prev.get(k) for k in ('developed_at', 'sample', 'rules')}]
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])
    for g in res['rules']['grid']:
        print(g)


if __name__ == '__main__':
    main()

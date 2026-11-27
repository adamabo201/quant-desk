"""Settlement lag on Kalshi daily-high weather markets: the evening favourite at the ask.

    python -m lab.research.studies.kalshi_weather_lag              # development window only (appends the 4 trials)
    python -m lab.research.studies.kalshi_weather_lag --holdout    # the one holdout look of the dev-selected rule
                                                          # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/kalshi-weather-settlement-lag.toml`` (pre-registered 2026-10-23).

* Universe: settled KXHIGH* markets of ``lab.research.studies.kalshi_weather.STATIONS``; event date D from the event ticker,
  every 2nd calendar date counted from the window start (all cities on that date).
* Decision at D, local clock hour 18 or 21 (the city's time zone). Quote: the latest hourly candle ending at or
  before t and at most 6 hours old, two-sided (0 < bid < ask < 1). Favourite: YES if the mid >= x, NO if the mid
  <= 1 - x. Entry: the favourite side's ask + 1c (skip above 0.99), taker fee at 100-lot rounding.
* One trade per market per rule. P&L per contract = payoff - entry - fee. Capital is locked from t to the close.
* Rules: hour {18, 21} x x {0.85, 0.95}; every rule is a trial. The dev-selected rule (highest event-clustered t
  with >= 200 trades and >= 100 city-days) gets one holdout look.
* Bar: holdout net > 0, >= 50 city-days, event- and date-clustered t >= 2, and annualized return on capital
  >= the mean 13-week T-bill over the holdout + 2%/yr.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.predmarkets import kalshi
from lab.research.studies import kalshi_weather as kw
from lab.research.studies.kalshi_weather import cluster_t

EXPERIMENT = 'kalshi-weather-settlement-lag'
STUDY = 'kalshi_weather_lag'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = kalshi.CACHE.parent / 'weather_lag'
SPREAD = 0.01
MAX_PRICE = 0.99
ORDER_SIZE = 100
CASH_SPREAD = 0.02
DAY = 86400


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'hours': list(exp.grid['decision_hour']),
            'thresholds': list(exp.grid['min_favourite_price']), 'every': int(f['sample_every_n_days']),
            'max_age_s': int(f['max_quote_age_hours']) * 3600, 'min_trades': int(f['min_trades']),
            'min_events': int(f['min_events'])}


# ---------------------------------------------------------------- markets and candles

def series_markets(series: str, lo: date, hi: date) -> list[dict]:
    path = CACHE / 'markets' / f'{series}_{lo}_{hi}.json'
    cached = kw._read(path)
    if cached is not None:
        return cached
    min_close = int(datetime(lo.year, lo.month, lo.day, tzinfo=timezone.utc).timestamp())
    seen: dict[str, dict] = {}
    for ep, params, stop in (('/markets', {'series_ticker': series, 'status': 'settled', 'min_close_ts': min_close}, None),
                             ('/historical/markets', {'series_ticker': series}, min_close)):
        for m in kalshi._page(ep, params, stop_before_close_ts=stop):
            try:
                d = kw.event_date(m['event_ticker'])
            except (ValueError, KeyError, IndexError):
                continue
            if lo <= d <= hi and m.get('result') in ('yes', 'no'):
                seen.setdefault(m['ticker'], kw._slim_market(m))
    out = sorted(seen.values(), key=lambda m: (m['event_ticker'], m['ticker']))
    kw._write(path, out)
    return out


def decision_ts(d: date, tz: str, hour: int) -> int:
    return int(datetime(d.year, d.month, d.day, hour, tzinfo=ZoneInfo(tz)).timestamp())


def universe(window: tuple[str, str], every: int, anchor: str) -> list[dict]:
    lo, hi = date.fromisoformat(window[0]), date.fromisoformat(window[1])
    a = date.fromisoformat(anchor)
    with ThreadPoolExecutor(6) as pool:
        lists = dict(zip(kw.STATIONS, pool.map(lambda s: series_markets(s, lo, hi), kw.STATIONS)))
    out = []
    for s, ms in lists.items():
        for m in ms:
            d = kw.event_date(m['event_ticker'])
            if (d - a).days % every == 0:
                out.append(m | {'series': s, 'date': d.isoformat()})
    return out


def event_candles(series: str, event: str, tickers: list[str], start_ts: int, end_ts: int) -> dict[str, list[dict]]:
    path = CACHE / 'candles' / series / f'{event}.json'
    out = kw._read(path) or {}
    missing = [t for t in tickers if t not in out]
    if not missing:
        return out
    params = {'start_ts': start_ts, 'end_ts': end_ts, 'period_interval': 60}
    d = kalshi.get('/markets/candlesticks', dict(params, market_tickers=','.join(missing)))
    for m in d.get('markets') or []:
        out[m['market_ticker']] = [kalshi._slim_candle(c) for c in m.get('candlesticks') or []]
    for t in missing:
        if t not in out:
            try:
                d = kalshi.get(f'/historical/markets/{t}/candlesticks', params)
                out[t] = [kalshi._slim_candle(c) for c in d.get('candlesticks') or []]
            except RuntimeError as e:
                if '404' not in str(e):
                    raise
                out[t] = []
    kw._write(path, out)
    return out


def fetch_candles(markets: list[dict], hours: list[int], max_age_s: int) -> dict[str, list[dict]]:
    events: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for m in markets:
        events[(m['series'], m['event_ticker'])].append(m)

    def one(item):
        (s, e), ms = item
        tz = kw.STATIONS[s][3]
        d = kw.event_date(e)
        start = min(decision_ts(d, tz, h) for h in hours) - max_age_s - 3600
        end = max(decision_ts(d, tz, h) for h in hours) + 3600
        return event_candles(s, e, sorted(m['ticker'] for m in ms), start, end)

    out: dict[str, list[dict]] = {}
    t0 = time.time()
    with ThreadPoolExecutor(8) as pool:
        for i, res in enumerate(pool.map(one, sorted(events.items()))):
            out.update(res)
            if (i + 1) % 500 == 0:
                print(f'  candles: {i + 1}/{len(events)} events, {kalshi.STATS} {time.time() - t0:.0f}s', flush=True)
    return out


def quote_at(candles: list[dict], t: int, max_age_s: int) -> tuple[float, float] | None:
    best = None
    for c in candles:
        if c['t'] <= t and (best is None or c['t'] > best['t']):
            best = c
    if best is None or t - best['t'] > max_age_s:
        return None
    bid, ask = best.get('bid'), best.get('ask')
    if bid is None or ask is None or not (0 < bid < ask < 1):
        return None
    return bid, ask


def observations(markets: list[dict], candles: dict[str, list[dict]], hours: list[int], max_age_s: int) -> pd.DataFrame:
    rows = []
    for m in markets:
        tz = kw.STATIONS[m['series']][3]
        d = date.fromisoformat(m['date'])
        close = kalshi._ts(m['close_time']) if m.get('close_time') else None
        for h in hours:
            t = decision_ts(d, tz, h)
            if close is not None and t >= close:
                continue
            q = quote_at(candles.get(m['ticker']) or [], t, max_age_s)
            if q is None:
                continue
            bid, ask = q
            rows.append({'ticker': m['ticker'], 'event': m['event_ticker'], 'date': m['date'], 'series': m['series'],
                         'hour': h, 'bid': bid, 'ask': ask, 'mid': (bid + ask) / 2, 'yes_won': m['result'] == 'yes',
                         'hold_days': max(3600, (close or t + DAY) - t) / DAY, 'source': m.get('source')})
    return pd.DataFrame(rows)


def build(window: tuple[str, str], cfg: dict, anchor: str) -> tuple[pd.DataFrame, dict]:
    mk = universe(window, cfg['every'], anchor)
    candles = fetch_candles(mk, cfg['hours'], cfg['max_age_s'])
    obs = observations(mk, candles, cfg['hours'], cfg['max_age_s'])
    sample = {'window': list(window), 'markets': len(mk), 'events': len({m['event_ticker'] for m in mk}),
              'series': len({m['series'] for m in mk}), 'quotes': len(obs),
              'sources': dict(pd.Series([m.get('source') for m in mk]).value_counts())}
    return obs, sample


# ---------------------------------------------------------------- rules

def trades(obs: pd.DataFrame, hour: int, x: float) -> pd.DataFrame:
    r = obs[obs['hour'] == hour].copy()
    if r.empty:
        return r
    yes = r['mid'] >= x
    no = r['mid'] <= 1 - x
    r = r[yes | no].copy()
    r['side'] = np.where(r['mid'] >= x, 'yes', 'no')
    r['price'] = np.where(r['side'] == 'yes', r['ask'], 1 - r['bid']) + SPREAD
    r = r[r['price'] <= MAX_PRICE].copy()
    r['fee'] = [kalshi.fee_per_contract(p, ORDER_SIZE) for p in r['price']]
    r['win'] = np.where(r['side'] == 'yes', r['yes_won'], ~r['yes_won']).astype(float)
    r['pnl'] = r['win'] - r['price'] - r['fee']
    return r


def rule_stats(obs: pd.DataFrame, hour: int, x: float) -> dict:
    r = trades(obs, hour, x)
    out = {'decision_hour': hour, 'min_favourite_price': x, 'trades': len(r),
           'events': int(r['event'].nunique()) if len(r) else 0}
    if len(r) < 2:
        return out
    cap = float((r['price'] * r['hold_days']).sum())
    out.update({'mean_pnl': float(r['pnl'].mean()), 't_event': cluster_t(r['pnl'], r['event']),
                't_date': cluster_t(r['pnl'], r['date']), 'hit_rate': float(r['win'].mean()),
                'mean_price': float(r['price'].mean()), 'mean_fee': float(r['fee'].mean()),
                'mean_hold_days': float(r['hold_days'].mean()),
                'roc_ann': float(r['pnl'].sum() / cap * 365) if cap > 0 else None})
    return out


def calibration(obs: pd.DataFrame) -> list[dict]:
    out = []
    for h, g in obs.groupby('hour'):
        for b, gg in g.groupby(pd.cut(g['mid'], [0, .02, .05, .10, .15, .50, .85, .90, .95, .98, 1.0])):
            if len(gg):
                out.append({'hour': int(h), 'bucket': str(b), 'n': len(gg), 'mean_mid': float(gg['mid'].mean()),
                            'yes_rate': float(gg['yes_won'].mean())})
    return out


def select(grid: list[dict], min_trades: int, min_events: int) -> dict | None:
    ok = [g for g in grid if g['trades'] >= min_trades and g['events'] >= min_events and
          isinstance(g.get('t_event'), float) and math.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def verdict(hold: dict, cash: float | None) -> tuple[str, str]:
    if hold.get('events', 0) < 50:
        return 'inconclusive', f"The selected rule traded only {hold.get('events', 0)} holdout city-days (needs 50)."
    bar = None if cash is None else cash + CASH_SPREAD
    if (hold.get('mean_pnl', 0) > 0 and hold.get('t_event', 0) >= 2 and hold.get('t_date', 0) >= 2
            and bar is not None and (hold.get('roc_ann') or -1) >= bar):
        return 'edge', 'The dev-selected rule clears the holdout bar: net > 0, clustered t >= 2 and the cash bar.'
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after the stressed fee and spread.'


# ---------------------------------------------------------------- run

def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'decision_hour': g['decision_hour'], 'min_favourite_price': g['min_favourite_price']},
                             'start': window[0], 'end': window[1], 'trades': g['trades'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'hit_rate': g.get('hit_rate'), 'roc_ann': g.get('roc_ann')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    obs, sample = build(tuple(cfg['dev']), cfg, cfg['dev'][0])
    grid = [rule_stats(obs, h, x) for h in cfg['hours'] for x in cfg['thresholds']]
    append_trials(grid, cfg['dev'], at, {'observations': obs, 'sample': sample}, provenance)
    sel = select(grid, cfg['min_trades'], cfg['min_events'])
    reason = 'Development window only; the holdout has not been looked at. ' + (
        f"Dev-selected rule: {sel['decision_hour']}:00 local, favourite >= {sel['min_favourite_price']:.2f}, "
        f"{sel['trades']} trades / {sel['events']} city-days, {100 * sel['mean_pnl']:+.2f}c per contract, "
        f"event t {sel['t_event']:.2f}, date t {sel['t_date']:.2f}." if sel else
        'No rule reached the minimum trades and city-days on dev.')
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample},
           'rules': {'grid': grid, 'selected': sel}, 'calibration_dev': calibration(obs) if len(obs) else [],
           'summary': {'verdict_reason': reason}, 'holdout': None}
    if sel is None:  # nothing to look at: the experiment fails on dev and the holdout stays unread
        res['verdict'] = 'no edge'
        res['summary']['verdict_reason'] = ('FAIL on the development window, holdout not looked at: no rule reached '
                                            f"{cfg['min_trades']} trades and {cfg['min_events']} city-days, and every rule lost money.")
    return res


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    sel = (res.get('rules') or {}).get('selected')
    if not sel:
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    obs, sample = build(tuple(cfg['holdout']), cfg, cfg['holdout'][0])
    hold = rule_stats(obs, sel['decision_hour'], sel['min_favourite_price'])
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD, 'cash_reason': cash_err,
                      'diagnostics': [rule_stats(obs, h, x) for h in cfg['hours'] for x in cfg['thresholds']]}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def _row(g: dict) -> str:
    if 'mean_pnl' not in g:
        return f"| {g['decision_hour']}:00 | {g['min_favourite_price']:.2f} | {g['trades']} | {g['events']} | — | — | — | — | — | — |"
    roc = '—' if g.get('roc_ann') is None else f"{g['roc_ann']:+.1%}"
    return (f"| {g['decision_hour']}:00 | {g['min_favourite_price']:.2f} | {g['trades']} | {g['events']} | "
            f"{100 * g['mean_pnl']:+.2f}c | {g['t_event']:.2f} | {g['t_date']:.2f} | {g['hit_rate']:.1%} | "
            f"{g['mean_price']:.3f} | {roc} |")


HEAD = ['| decision (local) | favourite >= | trades | city-days | P&L/contract | t (event) | t (date) | hit | price paid | ann. RoC |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    lines = ['# Settlement lag on Kalshi daily-high weather markets (evening favourite)', '',
             f"**{res['summary']['verdict_reason']}**", '',
             f"Sample: {d['markets']} settled markets / {d['events']} city-days over {d['series']} series, event dates "
             f"{d['window'][0]}..{d['window'][1]} (every 2nd date); {d['quotes']} two-sided quotes at the decisions. "
             f"Settlement sources in the rules text: {d['sources']}.", '',
             'Costs: the favourite side\'s ask + 1c and the taker fee at 100-lot rounding (lab.kalshi.fee_per_contract). '
             'Capital is locked from the decision to the market\'s close (about 01:00 local the next day).', '',
             '## Rules on the development window (every row is a trial)', ''] + HEAD + [_row(g) for g in res['rules']['grid']]
    lines += ['', '## Calibration at the decisions (dev, diagnostic)', '',
              '| hour | mid bucket | n | mean mid | YES rate |', '|---:|---|---:|---:|---:|']
    lines += [f"| {c['hour']} | {c['bucket']} | {c['n']} | {c['mean_mid']:.3f} | {c['yes_rate']:.3f} |"
              for c in res.get('calibration_dev') or []]
    h = res.get('holdout')
    if h:
        hd = res['sample']['holdout']
        lines += ['', '## Holdout (one look)', '',
                  f"{hd['markets']} markets / {hd['events']} city-days, {hd['window'][0]}..{hd['window'][1]}; "
                  f"mean 13-week T-bill {h['cash_rate']:.2%}, cash bar {h['cash_bar']:.2%}.", ''] + HEAD + [_row(h['selected'])]
        lines += ['', '### Every rule on the holdout (diagnostic, not trials)', ''] + HEAD + [_row(g) for g in h['diagnostics']]
    lines += ['', '## Caveats', '',
              '- In the evening most brackets have a one-sided book (dead brackets show no YES bid and a 1c ask), so '
              'only contested brackets carry a two-sided quote: the settlement lag is already priced at the 1c tick.',
              '- Hourly candles: the quote is the standing book at the end of the latest candle before t (up to 6 h old); '
              'the 1c spread stress stands in for movement since then.',
              '- The day\'s high is usually set by mid-afternoon but not always (fronts, warm nights); that residual '
              'risk is what the market prices and what the rule bets against.',
              '- Brackets within a city-day are dependent: t is clustered by city-day and by date.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.kalshi_weather_lag')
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

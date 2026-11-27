"""NWS point forecast vs the Kalshi mid on daily-high markets, the evening before the climate day.

    python -m lab.research.studies.kalshi_weather_nws [--fetch-only] [--holdout] [--force]   # without --holdout: discovery only

Experiment ``lab/experiments/kalshi-weather-nws-pfm.toml``. Hypothesis: the NWS forecasters'
own point forecast for the settlement station (the Point Forecast Matrices product, the same
numbers as the weather.gov point forecast), turned into bracket probabilities with a per-station
error distribution fitted on past forecast-vs-observed highs, prices Kalshi's daily-high brackets
better than the Kalshi mid in the last hours before the climate day starts, net of taker fees.

It differs from ``lab/research/studies/kalshi_weather.py`` (no edge) in the forecast (the human NWS point
forecast for the exact station, as issued, instead of ~24h-stale gridded model runs) and in the
timing (the freshest forecast right before the observation window instead of D-1 14:00 / D 08:00).

Design (fixed before looking at prices or P&L):

* Universe: the settled events sampled by ``kalshi_weather`` (every 3rd event date,
  2025-04-01..2026-09-22, all cities on a sampled date; its candle cache is reused), minus
  KXHIGHTHOU: Houston Hobby is not a PFM point (the nearest one, IAH, is 36 km away).
* Decision: D-1 22:00 local clock for event date D (the climate day starts at midnight local
  standard time, i.e. 00:00 or 01:00 local clock). Quote = latest hourly candle ending at or
  before the decision, two-sided (0 < bid < ask < 1).
* Forecast: from the newest PFM for the station's point received at least 5 minutes before the
  decision (IEM AFOS archive; products are public when issued), the larger of D's daytime Max and
  the 3-hourly temperatures inside D's climate day (``lab.predmarkets.weather.block_highs``).
* Error model: CLI high - forecast ~ Normal(bias, sd) per station, fitted on every discovery
  date (daily, not only sampled dates) with the same decision rule; the settled high is an
  integer, so P(Y = k) = Phi((k+.5-mu)/sd) - Phi((k-.5-mu)/sd).
* Costs (stressed, AGENTS.md): taker fee ceil(0.07*P*(1-P)) to the cent for a 1-contract order,
  plus a 1c spread stress (YES bought at ask + 1c, NO at 1 - bid + 1c). Edges are measured at the
  stressed price too. The unstressed P&L (quoted touch, 100-lot fee rounding) is reported only.
* Split: the first 60% of sampled event dates are discovery, the rest holdout (the same split as
  ``kalshi_weather``). Rule grid on discovery: edge threshold theta x side filter; one side per
  market. The rule with the highest event-clustered t (>= MIN_TRADES trades) is evaluated on the
  holdout once. Every grid rule is appended to ``results/trials.jsonl``.
* Verdict bar (fixed in advance): the scanner 'promising' bar and the AGENTS.md go-live bar,
  applied to the one-time holdout of the selected rule: net P&L per contract > 0 after stressed
  costs, >= 50 independent events (city x date), event-clustered t >= 2 and date-clustered t >= 2.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.parse
import urllib.request
from bisect import bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from lab.research import registry
from lab.predmarkets import kalshi, weather
from lab.predmarkets.event_match import stressed_fee  # ceil(0.07 * P * (1 - P)) to the cent, one contract
from lab.research.studies import kalshi_weather as kw

EXPERIMENT = 'kalshi-weather-nws-pfm'
RESULTS = kw.RESULTS
TRIALS = RESULTS / 'trials.jsonl'
CACHE = kw.CACHE
PFM_CACHE = CACHE / 'pfm'
IEM_AFOS = 'https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py'

SERIES = tuple(s for s in weather.STATIONS if s != 'KXHIGHTHOU')
DECISION_HOUR = 22                 # local clock, the evening before the climate day
MIN_SD = 1.0
MIN_TRADES = 150
MIN_EVENTS = 50
SPREAD_STRESS = 0.01
THETAS = (0.0, 0.03, 0.05, 0.10)
SIDE_FILTERS = ('both', 'yes_only', 'no_only')
PFM_START = date.fromisoformat(kw.WINDOW_START)
PFM_END = date.fromisoformat(kw.WINDOW_END)


# ---------------------------------------------------------------- data

def decision_ts(d: date, tz: str) -> int:
    """Unix time of the decision for event date d: D-1 DECISION_HOUR:00 local clock."""
    dd = d - timedelta(days=1)
    return int(datetime(dd.year, dd.month, dd.day, DECISION_HOUR, tzinfo=ZoneInfo(tz)).timestamp())


def _afos(params: dict) -> str:
    q = urllib.parse.urlencode(params)
    for attempt in range(6):
        try:
            req = urllib.request.Request(f'{IEM_AFOS}?{q}', headers={'User-Agent': 'research-desk/lab (weather study)'})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read().decode('latin-1')
        except Exception:
            if attempt == 5:
                raise
            time.sleep(5 * 2 ** attempt)
    raise RuntimeError('unreachable')


def pfm_group_month(wfo: str, tz: str, month: date) -> dict[str, list]:
    """For one office and time zone, the newest PFM received by IEM at least 5 minutes before each
    day's decision (AFOS archive, ``limit=1`` newest-first), parsed for the group's stations.
    Returns {series: [[issued_ts, {date: forecast high}], ...]}. The cache keeps each product's header
    and the group's point blocks (not the parse), so parser changes need no new download."""
    group = [s for s in SERIES if weather.STATIONS[s].wfo == wfo and weather.STATIONS[s].tz == tz]
    path = PFM_CACHE / f"{wfo}_{tz.replace('/', '-')}_{month:%Y-%m}.json"
    cached = kw._read(path)
    if cached is None:
        cached = {'products': []}
        d = month
        while d.month == month.month and d <= PFM_END:
            t = decision_ts(d, tz) - weather.AVAILABLE_AFTER
            fmt = lambda x: datetime.fromtimestamp(x, timezone.utc).strftime('%Y-%m-%dT%H:%MZ')
            raw = _afos({'pil': f'PFM{wfo}', 'sdate': fmt(t - 36 * 3600), 'edate': fmt(t), 'fmt': 'text', 'limit': 1})
            for text in weather.split_products(raw)[:1]:
                m = weather._ISSUED.search(text)
                head = text[:m.end()] if m else ''
                blocks = [b for b in (weather.point_block(text, weather.STATIONS[s].lat, weather.STATIONS[s].lon) for s in group) if b]
                cached['products'].append({'decision': t + weather.AVAILABLE_AFTER, 'text': '$$'.join([head, *dict.fromkeys(blocks)])})
            d += timedelta(days=1)
        kw._write(path, cached)
    out: dict[str, list] = {s: [] for s in group}
    for prod in cached['products']:
        for s in group:
            parsed = weather.parse_pfm(prod['text'], s)
            if parsed and parsed[0].timestamp() + weather.AVAILABLE_AFTER <= prod['decision']:
                out[s].append([int(parsed[0].timestamp()), parsed[1]])
    return out


def pfm_forecasts(threads: int = 6) -> dict[str, list]:
    """The decision-time PFM forecast per series and date over the window, sorted by issuance."""
    groups = sorted({(weather.STATIONS[s].wfo, weather.STATIONS[s].tz) for s in SERIES})
    months, m = [], date(PFM_START.year, PFM_START.month, 1)
    while m <= PFM_END:
        months.append(m)
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    jobs = [(w, tz, mo) for w, tz in groups for mo in months]
    out: dict[str, list] = defaultdict(list)
    t0 = time.time()
    with ThreadPoolExecutor(threads) as pool:
        for i, res in enumerate(pool.map(lambda j: pfm_group_month(*j), jobs)):
            for s, rows in res.items():
                out[s] += rows
            if (i + 1) % 25 == 0:
                print(f'  pfm: {i + 1}/{len(jobs)} office-months, {time.time() - t0:.0f}s', flush=True)
    return {s: sorted(rows, key=lambda r: r[0]) for s, rows in out.items()}


class ForecastBook:
    """Point-in-time lookup: the newest forecast for a date that was public at a given time."""

    def __init__(self, rows: list):
        self.rows = rows
        self.times = [r[0] + weather.AVAILABLE_AFTER for r in rows]

    def at(self, t: int, day: str) -> tuple[float, int] | None:
        """(forecast max for `day`, issued ts) from the newest product public at t that has it."""
        i = bisect_right(self.times, t) - 1
        while i >= 0 and self.times[i] > t - 3 * 86400:
            v = self.rows[i][1].get(day)
            if v is not None:
                return float(v), self.rows[i][0]
            i -= 1
        return None


# ---------------------------------------------------------------- model

def forecast_frame(books: dict[str, ForecastBook], split: str) -> pd.DataFrame:
    """Forecast (at the decision) and CLI high for every station and date in the window."""
    lo, hi = date.fromisoformat(kw.WINDOW_START), date.fromisoformat(kw.WINDOW_END)
    rows = []
    for s in SERIES:
        cli = kw.cli_highs(s)
        tz = weather.STATIONS[s].tz
        for i in range((hi - lo).days + 1):
            d = lo + timedelta(days=i)
            t = decision_ts(d, tz)
            f = books[s].at(t, d.isoformat())
            rows.append({'series': s, 'date': d.isoformat(), 'cli_high': cli.get(d.isoformat(), np.nan),
                         'forecast': f[0] if f else np.nan, 'age_h': (t - f[1]) / 3600 if f else np.nan,
                         'half': 'discovery' if d.isoformat() < split else 'holdout'})
    return pd.DataFrame(rows)


def fit_errors(ff: pd.DataFrame) -> dict[str, dict]:
    disc = ff[(ff['half'] == 'discovery')].dropna(subset=['cli_high', 'forecast'])
    out = {}
    for s, g in disc.groupby('series'):
        r = g['cli_high'] - g['forecast']
        out[s] = {'bias': round(float(r.mean()), 3), 'sd': round(max(MIN_SD, float(r.std())), 3), 'n': int(len(g))}
    return out


def observations(markets: list[dict], books: dict[str, ForecastBook], params: dict, split: str) -> tuple[pd.DataFrame, dict]:
    events: dict[str, list[dict]] = defaultdict(list)
    for m in markets:
        events[m['event_ticker']].append(m)
    rows, skipped = [], defaultdict(int)
    for e, ms in events.items():
        s = ms[0]['series']
        if sum(m['result'] == 'yes' for m in ms) != 1:
            skipped['event_not_exactly_one_yes'] += 1
            continue
        d = kw.event_date(e)
        st = weather.STATIONS[s]
        t = decision_ts(d, st.tz)
        f = books[s].at(t, d.isoformat())
        if f is None or s not in params:
            skipped['no_forecast'] += len(ms)
            continue
        path = CACHE / 'candles' / s / f'{e}.json'
        cndl = kw._read(path)
        if cndl is None:
            skipped['no_candle_file'] += len(ms)
            continue
        mu, sd = f[0] + params[s]['bias'], params[s]['sd']
        for m in ms:
            if not (kalshi.ts(m['open_time']) <= t < kalshi.ts(m['close_time'])):
                skipped['not_open'] += 1
                continue
            cs = cndl.get(m['ticker']) or []
            c = kw.quote_at(cs, t)
            if c is None:
                skipped['no_candle'] += 1
                continue
            bid, ask = c['bid'], c['ask']
            if bid is None or ask is None or not (0 < bid < ask < 1):
                skipped['one_sided'] += 1
                continue
            y = 1 if m['result'] == 'yes' else 0
            p = weather.bracket_prob(mu, sd, m['strike_type'], m['floor_strike'], m['cap_strike'])
            cy, cn = min(0.99, ask + SPREAD_STRESS), min(0.99, 1 - bid + SPREAD_STRESS)
            rows.append({
                'ticker': m['ticker'], 'event': e, 'series': s, 'date': d.isoformat(), 'source': m['source'],
                'half': 'discovery' if d.isoformat() < split else 'holdout', 'strike_type': m['strike_type'],
                'forecast': f[0], 'age_h': (t - f[1]) / 3600, 'p': p, 'mu': mu, 'sd': sd, 'bid': bid, 'ask': ask,
                'mid': (bid + ask) / 2, 'spread': ask - bid, 'stale_h': (t - c['t']) / 3600,
                'vol24': float(sum(x['vol'] for x in cs if t - 86400 < x['t'] <= t)), 'y': y,
                'cost_yes': cy, 'cost_no': cn,
                'edge_yes': p - cy - stressed_fee(cy), 'edge_no': (1 - p) - cn - stressed_fee(cn),
                'pnl_yes': y - cy - stressed_fee(cy), 'pnl_no': (1 - y) - cn - stressed_fee(cn),
                'pnl_yes_touch': y - ask - kw.taker_fee(ask), 'pnl_no_touch': (1 - y) - (1 - bid) - kw.taker_fee(1 - bid),
            })
    return pd.DataFrame(rows), dict(skipped)


# ---------------------------------------------------------------- rules & statistics

def rule_grid() -> list[dict]:
    return [{'theta': th, 'sides': sd} for th in THETAS for sd in SIDE_FILTERS]


def trades(df: pd.DataFrame, rule: dict) -> pd.DataFrame:
    yes_ok, no_ok = df['edge_yes'] > rule['theta'], df['edge_no'] > rule['theta']
    if rule['sides'] == 'yes_only':
        no_ok &= False
    elif rule['sides'] == 'no_only':
        yes_ok &= False
    take_yes = yes_ok & (~no_ok | (df['edge_yes'] >= df['edge_no']))
    take_no = no_ok & ~take_yes
    t = pd.concat([df[take_yes].assign(side='yes', pnl=lambda x: x['pnl_yes'], pnl_touch=lambda x: x['pnl_yes_touch'],
                                       cost=lambda x: x['cost_yes'], edge=lambda x: x['edge_yes']),
                   df[take_no].assign(side='no', pnl=lambda x: x['pnl_no'], pnl_touch=lambda x: x['pnl_no_touch'],
                                      cost=lambda x: x['cost_no'], edge=lambda x: x['edge_no'])])
    return t.sort_values(['date', 'ticker'])


def rule_stats(df: pd.DataFrame, rule: dict, full: bool = False) -> dict:
    t = trades(df, rule)
    res = dict(rule, trades=len(t), events=int(t['event'].nunique()) if len(t) else 0,
               days=int(t['date'].nunique()) if len(t) else 0)
    if len(t) < 2:
        return res
    pnl = t['pnl'].to_numpy()
    res |= {'mean_pnl': kw._r(pnl.mean(), 5), 't_event': kw._r(kw.cluster_t(pnl, t['event']), 2),
            't_date': kw._r(kw.cluster_t(pnl, t['date']), 2), 'hit_rate': kw._r((pnl > 0).mean()),
            'win_rate': kw._r(np.where(t['side'] == 'yes', t['y'], 1 - t['y']).mean()),
            'total_pnl': kw._r(pnl.sum(), 2), 'mean_pnl_touch_unstressed': kw._r(t['pnl_touch'].mean(), 5),
            'brier_model': kw._r(kw.brier(t['p'], t['y'])), 'brier_mid': kw._r(kw.brier(t['mid'], t['y']))}
    if full:
        by_day = t.groupby('date')['pnl'].sum()
        cum = by_day.cumsum()
        res |= {'mean_edge_claimed': kw._r(t['edge'].mean(), 4), 'mean_cost': kw._r(t['cost'].mean(), 4),
                'yes_trades': int((t['side'] == 'yes').sum()), 'no_trades': int((t['side'] == 'no').sum()),
                'event_cluster95': [kw._r(x, 5) for x in kw.cluster_ci(pnl, t['event'])],
                'worst_day_pnl': kw._r(by_day.min(), 3), 'max_drawdown': kw._r((cum - cum.cummax()).min(), 3),
                'median_spread': kw._r(t['spread'].median(), 4),
                'by_series': {s: {'n': len(v), 'mean_pnl': kw._r(v['pnl'].mean(), 4)} for s, v in t.groupby('series')},
                'by_side': {s: {'n': len(v), 'mean_pnl': kw._r(v['pnl'].mean(), 4)} for s, v in t.groupby('side')}}
    return res


def brier_table(df: pd.DataFrame) -> dict:
    out = {}
    fair = (df['spread'] <= 0.03) & df['mid'].between(0.05, 0.95)
    for (half, subset), g in df.assign(subset=np.where(fair, 'tight', 'other')).groupby(['half', 'subset']):
        out.setdefault(half, {})[subset] = _brier_cell(g)
    for half, g in df.groupby('half'):
        out.setdefault(half, {})['all'] = _brier_cell(g)
    return out


def _brier_cell(g: pd.DataFrame) -> dict:
    pm, pk, y = g['p'].to_numpy(), g['mid'].to_numpy(), g['y'].to_numpy()
    diff = (pm - y) ** 2 - (pk - y) ** 2
    return {'markets': len(g), 'events': int(g['event'].nunique()), 'brier_model': kw._r(kw.brier(pm, y)),
            'brier_market_mid': kw._r(kw.brier(pk, y)), 'brier_blend_50_50': kw._r(kw.brier((pm + pk) / 2, y)),
            'model_minus_market': kw._r(diff.mean(), 5), 't_event': kw._r(kw.cluster_t(diff, g['event']), 2)}


def verdict(hold: dict) -> tuple[str, str]:
    n, m = hold.get('events', 0), hold.get('mean_pnl')
    if n < MIN_EVENTS or m is None:
        return 'inconclusive', f'The selected rule traded only {n} independent holdout events (needs {MIN_EVENTS}).'
    if m > 0 and (hold.get('t_event') or 0) >= 2 and (hold.get('t_date') or 0) >= 2:
        return 'edge', ('The discovery-selected rule is profitable on the holdout after stressed fees and a 1c spread, '
                        'with event- and date-clustered t >= 2.')
    if m <= 0:
        return 'no edge', 'The discovery-selected rule loses money on the holdout after stressed fees and a 1c spread.'
    return 'inconclusive', 'Holdout P&L is positive but not significant (event/date-clustered t < 2).'


def append_trials(grid: list[dict], split: str, inputs: dict, provenance: tuple[str | None, str]) -> None:
    """Every discovery configuration is a trial (append-only, as registry.develop does), stamped with the
    fingerprint of the loaded ``inputs`` (#2099)."""
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'config': {'theta': g['theta'], 'sides': g['sides']},
                             'start': kw.WINDOW_START, 'end': split, 'kind': 'kalshi_study', 'trades': g['trades'],
                             'events': g['events'], 'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'),
                             't_date': g.get('t_date'), 'hit_rate': g.get('hit_rate')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


# ---------------------------------------------------------------- report

def c(x, nd=1):
    return '—' if x is None else f'{x * 100:.{nd}f}'


def write_markdown(res: dict, path: Path) -> None:
    s, b, sel, h = res['sample'], res['brier'], res['rules']['selected_discovery'], res['holdout']['selected']
    e = res['summary']['error_model']
    lines = [
        '# NWS point forecast vs Kalshi daily-high markets (D-1 22:00 local)',
        '',
        f"**Verdict: {res['verdict']}.** {res['summary']['verdict_reason']}",
        '',
        f"Experiment `{EXPERIMENT}`. Sample: {s['events']:,} settled events ({s['markets']:,} markets) over {s['series']} city series, "
        f"event dates {s['window'][0]} to {s['window'][1]} (every {kw.SAMPLE_EVERY_N_DAYS}rd date); {s['observations']:,} two-sided "
        f"quotes at the decision. Discovery = dates before {s['split']}, holdout after. Forecast: the newest NWS Point Forecast "
        f"Matrices for the settlement station's point, issued ≥5 min before D-1 22:00 local, as max(daytime Max, 3-hourly "
        f"temperatures in the climate day) (median age "
        f"{s['forecast_age_h_median']:.1f}h). Error model per station, fitted on {e['n_discovery_days']:,} discovery station-days: "
        f"median sd {e['median_sd']}°F, median bias {e['median_bias']:+}°F (CLI high − PFM forecast high).",
        '',
        '## Does the model beat the Kalshi mid? (Brier, lower is better)',
        '',
        '| half | quotes | subset | model | Kalshi mid | 50/50 blend | model − mid (t, event-clustered) |',
        '|---|---:|---|---:|---:|---:|---:|',
    ]
    for half in ('discovery', 'holdout'):
        for subset in ('all', 'tight'):
            x = b.get(half, {}).get(subset)
            if x:
                lines.append(f"| {half} | {x['markets']:,} | {subset} | {x['brier_model']:.4f} | {x['brier_market_mid']:.4f} | "
                             f"{x['brier_blend_50_50']:.4f} | {x['model_minus_market']:+.4f} ({x['t_event']}) |")
    lines += ['', '`tight` = spread ≤ 3c and mid 5–95c (where the mid is a real price).', '',
              '## Trading rule (stressed costs: fee ceil(0.07·P·(1−P)) to the cent + 1c spread)', '',
              f"Grid: {res['rules']['configs_evaluated']} rules (θ ∈ {list(THETAS)} × sides {list(SIDE_FILTERS)}), all appended to "
              f"`results/trials.jsonl`. Selected by max event-clustered t with ≥{MIN_TRADES} discovery trades: "
              f"**θ={sel['theta']}, sides={sel['sides']}**. {res['rules']['note']}", '',
              '| half | trades | independent events | days | hit rate | net P&L/contract ¢ | unstressed ¢ | t (event) | t (date) | '
              'Brier model / mid (traded) |',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for half, x in (('discovery', sel), ('holdout', h)):
        lines.append(f"| {half} | {x.get('trades', 0):,} | {x.get('events', 0):,} | {x.get('days', 0)} | {c(x.get('hit_rate'))}% | "
                     f"{c(x.get('mean_pnl'), 2)} | {c(x.get('mean_pnl_touch_unstressed'), 2)} | {x.get('t_event')} | {x.get('t_date')} | "
                     f"{x.get('brier_model')} / {x.get('brier_mid')} |")
    lines += ['', '## Caveats', ''] + [f'- {x}' for x in res['summary']['caveats']]
    path.write_text('\n'.join(lines) + '\n')


# ---------------------------------------------------------------- main

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--fetch-only', action='store_true', help='download and parse the PFM archive, then stop')
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule (needs HOLDOUT_REVIEW)')
    ap.add_argument('--force', action='store_true', help='re-run after a holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    out_json = RESULTS / 'kalshi_weather_nws.json'
    previous = json.loads(out_json.read_text()) if out_json.exists() else None
    if previous and previous.get('holdout') and not args.force and not args.fetch_only:
        raise SystemExit(f'{EXPERIMENT}: the holdout was already evaluated on {previous.get("run_at")}; '
                         're-running needs --force and is recorded as contaminated')
    t0 = time.time()
    provenance = registry.provenance_start()
    print('PFM archive ...', flush=True)
    books = {s: ForecastBook(rows) for s, rows in pfm_forecasts().items()}
    if args.fetch_only:
        print({s: len(b.rows) for s, b in books.items()})
        return

    markets = [m for m in kw.load_universe() if m['series'] in SERIES]
    all_dates = sorted({m['date'] for m in kw.load_universe()})
    split = all_dates[int(len(all_dates) * kw.DISCOVERY_FRAC)]      # identical to kalshi_weather's split
    ff = forecast_frame(books, split)
    params = fit_errors(ff)
    df, skipped = observations(markets, books, params, split)
    df.to_parquet(CACHE / 'observations_nws.parquet', index=False)
    disc, hold = df[df['half'] == 'discovery'], df[df['half'] == 'holdout']

    grid = [rule_stats(disc, r) for r in rule_grid()]
    append_trials(grid, split, {'discovery': disc, 'error_model': params}, provenance)
    ranked = sorted((g for g in grid if g['trades'] >= MIN_TRADES and g.get('t_event') is not None),
                    key=lambda g: g['t_event'], reverse=True)
    sel = {k: ranked[0][k] for k in ('theta', 'sides')} if ranked else {'theta': 0.05, 'sides': 'both'}
    if not args.holdout:  # #2184: a run without --holdout develops only; the look is its own reviewed run
        print(f'{EXPERIMENT}: dev selected {sel}; holdout not looked at (--holdout with HOLDOUT_REVIEW)')
        return
    sel_disc, sel_hold = rule_stats(disc, sel, full=True), rule_stats(hold, sel, full=True)
    v, reason = verdict(sel_hold)
    brier = brier_table(df)
    better = [half for half in ('discovery', 'holdout') if brier.get(half, {}).get('all', {}).get('brier_model', 1) <
              brier.get(half, {}).get('all', {}).get('brier_market_mid', 0)]
    reason += (f" On Brier the model beats the Kalshi mid in {len(better)} of 2 halves "
               f"({'discovery' if 'discovery' in better else ''}{' and ' if len(better) == 2 else ''}{'holdout' if 'holdout' in better else ''})."
               if better else ' On Brier the Kalshi mid beats the model in both halves: the market already prices more than the NWS point forecast.')
    n_pos_sig = sum(1 for g in grid if (g.get('mean_pnl') or 0) > 0 and (g.get('t_event') or 0) >= 2)
    n_pos = sum(1 for g in grid if (g.get('mean_pnl') or 0) > 0)
    bonf = NormalDist().inv_cdf(1 - 0.05 / (2 * len(grid)))

    fr = ff.dropna(subset=['cli_high', 'forecast'])
    resid = fr['cli_high'] - fr['forecast']
    evs = {m['event_ticker'] for m in markets}
    caveats = [
        'Forecast high = max(PFM daytime Max, 3-hourly PFM temperatures inside the climate day): the Max covers only '
        '7am–7pm while the settlement high covers midnight to midnight local standard time. This construction was fixed '
        'after inspecting forecast-vs-CLI errors (no prices) on part of the archive, where pre-frontal midnight highs and a '
        'column-dating bug in mid-day updates showed up; per-station bias/sd absorb the rest.',
        f"Forecast coverage: {int(ff['forecast'].notna().sum()):,} of {len(ff):,} station-days have a PFM Max public at the decision; "
        f"median forecast age {fr['age_h'].median():.1f}h (the afternoon issuance), 90th pct {fr['age_h'].quantile(0.9):.1f}h.",
        f"Full-window PFM skill (reported, not used for fitting): MAE {float((resid - resid.groupby(fr['series']).transform('mean')).abs().mean()):.2f}°F "
        f"after per-station bias, raw bias {float(resid.mean()):+.2f}°F over {len(fr):,} station-days.",
        'Quotes are hourly candle closes (top of book, no size); fills of 1 contract at the stressed price are assumed. '
        f"Median quote staleness {df['stale_h'].median():.1f}h, 90th pct {df['stale_h'].quantile(0.9):.1f}h; median spread "
        f"{df['spread'].median() * 100:.1f}c; median prior-24h volume {df['vol24'].median():,.0f} contracts per bracket.",
        'The earlier study (`kalshi_weather`, no edge) already examined these market dates with model forecasts at other times, '
        'so the holdout period is not unseen data in the broad sense; this experiment\'s forecast, decision time and rules are new.',
        'Settlement moved from the NWS Daily Climate Report to The Weather Company in Aug 2026; the IEM CLI archive agreed with '
        "Kalshi's settled value on every checked event (kalshi_weather), and P&L uses Kalshi's own result.",
        'KXHIGHTHOU (Houston Hobby) is excluded: Hobby is not a PFM point.',
    ]
    res = {
        'experiment': EXPERIMENT, 'verdict': v, 'run_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'contaminated': bool(previous and previous.get('holdout')),
        'previous_holdouts': ([*(previous.get('previous_holdouts') or []), {'run_at': previous.get('run_at'),
                                                                             'selected': previous['holdout'].get('selected')}]
                              if previous and previous.get('holdout') else []),
        'summary': {
            'verdict_reason': reason,
            'bar': f'holdout of the discovery-selected rule: net P&L > 0 after stressed costs, >= {MIN_EVENTS} independent events, '
                   'event- and date-clustered t >= 2 (the scanner "promising" / AGENTS.md go-live bar)',
            'error_model': {'params': params, 'median_sd': round(float(np.median([p['sd'] for p in params.values()])), 2),
                            'median_bias': round(float(np.median([p['bias'] for p in params.values()])), 2),
                            'n_discovery_days': int(sum(p['n'] for p in params.values())),
                            'decision': f'D-1 {DECISION_HOUR}:00 local clock', 'fitted_on': f'dates < {split}'},
            'caveats': caveats, 'runtime_seconds': round(time.time() - t0),
        },
        'sample': {'window': [kw.WINDOW_START, kw.WINDOW_END], 'split': split, 'series': len({m['series'] for m in markets}),
                   'markets': len(markets), 'events': len(evs), 'observations': len(df),
                   'events_by_half': {h_: int(g['event'].nunique()) for h_, g in df.groupby('half')},
                   'observations_by_half': {h_: int(len(g)) for h_, g in df.groupby('half')},
                   'forecast_age_h_median': float(df['age_h'].median()), 'skipped': skipped},
        'brier': brier,
        'rules': {'configs_evaluated': len(grid), 'min_trades': MIN_TRADES, 'selected': sel, 'selected_discovery': sel_disc,
                  'grid_discovery': grid, 'bonferroni_t': round(bonf, 2),
                  'note': f'{n_pos} of {len(grid)} discovery rules had positive net P&L, {n_pos_sig} with event t ≥ 2 '
                          f'(Bonferroni bar ≈ {bonf:.2f}).'},
        'holdout': {'selected': sel_hold,
                    'grid_diagnostic': {'note': 'every grid rule on the holdout, NOT used for selection',
                                        'rules': [rule_stats(hold, r) for r in rule_grid()]}},
    }
    out_json.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / 'kalshi_weather_nws.md')
    print(f'verdict: {v} — {reason}')
    print(f'wrote {out_json} and .md in {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()

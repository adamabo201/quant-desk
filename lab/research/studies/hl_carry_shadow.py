"""perp-funding-carry-hl1: the forward Hyperliquid carry shadow's mechanics replay and its one look.

    python -m lab.research.studies.hl_carry_shadow --replay                 # dev: mechanics only, NOT evidence
    python -m lab.research.studies.hl_carry_shadow --look [--live-dir DIR]  # the one look, on or after the pinned end + 1 day

Every design choice is fixed in ``lab/experiments/perp-funding-carry-hl1.toml``; the rule, costs and capital are
applied by ``lab.scanners.hl_carry.replay`` (the recorder's own replay, through ``lab.research.studies.funding_carry.simulate_sleeve``).

* ``--replay`` runs both arms over the dev window on history perp-funding-carry already looked at, with the
  Hyperliquid perp's 00:00 price standing in for the spot leg (Unit spot did not exist for most of it, so the basis is
  zero) and the fallback half-spreads. It checks the code and writes ``dev_replay`` into
  ``results/hl_carry_shadow.json``: no verdict and no trial.
* ``--look`` re-reads the forward window's funding prints and daily opens from the public endpoint, takes the
  half-spreads from the recorder's files when ``--live-dir`` points at a copy of ``<LAB_LIVE_DIR>``, checks the
  recorder's prints against the public ones, appends the 2 trials and writes the verdict. A second look needs
  ``--force`` (contaminated); a look before the end date needs ``--force`` too and is recorded as ``early_look``, which
  fails the verdict.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from lab.research import metrics, registry
from lab.scanners import hl_carry
from lab.research.studies import xvenue_common as xc

EXPERIMENT = hl_carry.EXPERIMENT
STUDY = 'hl_carry_shadow'
OUT = xc.RESULTS / f'{STUDY}.json'
EXCESS_BAR = 0.02  # per year over the mean 13-week T-bill (the pre-registration's pass_bar)
LABEL = 'mechanics replay on already-seen history, perp price as both legs: NOT evidence'


def _load() -> dict:
    return json.loads(OUT.read_text()) if OUT.exists() else {}


def bench_returns(daily: list[dict]) -> pd.Series:
    """BTC perp 00:00 open-to-open returns, indexed by the day the return starts."""
    s = pd.Series({pd.Timestamp(r['day']): r['perp_open'] for r in daily if r['coin'] == 'BTC'}).sort_index()
    return (s.shift(-1) / s - 1).dropna()


def arm_stats(arms: dict, bench: pd.Series) -> dict:
    out = {}
    for arm, res in arms.items():
        r = res['returns']
        comp = {c: s for c, s in res['sleeves'].items()}
        st = xc.stats(r, bench)
        if comp:
            frame = pd.concat(comp)
            n = max(len(r), 1)
            for k in ('funding', 'basis', 'cost'):
                st[f'{k}_per_year'] = xc.r(float(frame[k].groupby(level=1).mean().sum() / n * 365), 5)
            st['time_in_market'] = xc.r(float((frame['pos'] != 0).mean()), 3)
            st['rebalances'] = int(frame['rebalance'].sum())
        st['missing'] = res['missing']
        out[arm] = st
    return out


def replay_main() -> dict:
    from lab.research.studies import xvenue_data as xd
    exp = hl_carry.spec()
    lo, hi = exp['dev']
    warm = (date.fromisoformat(lo) - timedelta(days=hl_carry.WARMUP_DAYS + 30)).isoformat()
    end = (date.fromisoformat(hi) + timedelta(days=2)).isoformat()
    funding, daily = [], []
    for coin in hl_carry.coins():
        prints = xd.funding('hyperliquid', coin, warm, f'{(date.fromisoformat(hi) + timedelta(days=1)).isoformat()}T06:00:00')
        funding += [{'coin': coin, 'time': int(t.value // 1_000_000), 'rate': float(v)} for t, v in prints.items()]
        px = xd.daily_close('hyperliquid', coin, 'perp', warm, end)
        daily += [{'coin': coin, 'day': str(d.date()), 'spot_open': float(v), 'perp_open': float(v)} for d, v in px.items()]
    arms = hl_carry.replay(funding, daily, [], lo, hi)
    res = {'run_at': xc.now(), 'window': [lo, hi], 'label': LABEL, 'arms': arm_stats(arms, bench_returns(daily)),
           'cash_rate': xc.cash_rate(lo, hi), 'prints': len(funding), 'days': len(daily)}
    state = _load()
    state.update({'experiment': EXPERIMENT, 'dev_replay': xc.jsonable(res)})
    OUT.write_text(json.dumps(state, indent=1) + '\n')
    print(f'{EXPERIMENT}: dev replay written ({LABEL})')
    return res


def mismatches(recorded: list[dict], public: list[dict]) -> list[dict]:
    """Prints of the same coin and hour whose rates differ (a missing hour is not a mismatch)."""
    pub = {(r['coin'], int(r['time'])): float(r['rate']) for r in public}
    return [{'coin': r['coin'], 'time': int(r['time']), 'recorded': r['rate'], 'public': pub[(r['coin'], int(r['time']))]}
            for r in recorded if (r['coin'], int(r['time'])) in pub and abs(pub[(r['coin'], int(r['time']))] - float(r['rate'])) > 1e-12]


def look_main(live_dir: str | None, force: bool, call=None, today: date | None = None) -> dict:
    call = call or hl_carry.post
    start, end = hl_carry.window()
    look_day = date.fromisoformat(end) + timedelta(days=1)
    today = today or datetime.now(timezone.utc).date()
    early = today < look_day
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the holdout is pinned to end {end}; the look is on or after {look_day}. '
                         'An earlier look needs --force, is recorded as early_look and fails the verdict')
    previous = xc.guard_one_look(OUT, EXPERIMENT, force)
    provenance = registry.provenance_start()
    tokens = hl_carry.coins()
    from_ms = hl_carry._ms(start) - hl_carry.WARMUP_DAYS * hl_carry.DAY
    to_ms = hl_carry._ms(look_day.isoformat()) + hl_carry.HOUR
    pairs = hl_carry.spot_pairs(call, tokens)
    funding, daily = [], []
    for coin in tokens:
        funding += hl_carry.funding_prints(call, coin, from_ms, to_ms)
        perp = hl_carry.day_opens(call, coin, from_ms, to_ms)
        spot = hl_carry.day_opens(call, pairs[coin], from_ms, to_ms)
        daily += [{'coin': coin, 'day': d, 'spot_pair': pairs[coin], 'spot_open': spot[d], 'perp_open': perp[d]}
                  for d in sorted(set(perp) & set(spot))]
    books, bad = [], []
    if live_dir:
        base = hl_carry.live_dir(live_dir)
        books = hl_carry.read(base / hl_carry.BOOKS_FILE)
        bad = mismatches(hl_carry.read(base / hl_carry.FUNDING_FILE), funding)
    arms = hl_carry.replay(funding, daily, books, start, end)
    stats = arm_stats(arms, bench_returns(daily))
    cash = xc.cash_rate(start, end)
    srs = [s.get('sr_per_period') for s in stats.values() if s.get('sr_per_period') is not None]
    looks = 1 + len(xc.previous_holdouts(previous))
    verdicts = {}
    for arm, st in stats.items():
        r = arms[arm]['returns'].dropna()
        dsr = metrics.dsr(r, srs) if len(r) > 20 and len(srs) == len(stats) else 0.0
        v, reasons = xc.gate(dsr, len(stats), st, looks)
        excess = None if cash is None or st.get('ann_return') is None else st['ann_return'] - cash
        extra = [(excess is not None and excess >= EXCESS_BAR,
                  f"excess over the T-bill {'—' if excess is None else f'{excess:.2%}'}/yr vs {EXCESS_BAR:.0%}"),
                 (not early, 'look on or after the pinned end' if not early else f'early look on {today} (before {look_day})'),
                 (not bad, f'{len(bad)} recorded prints disagree with the public ones')]
        failed = [m for ok, m in extra if not ok]
        if v == 'edge' and not failed:
            verdicts[arm] = ('edge', reasons + [m for _, m in extra])
        else:
            verdicts[arm] = ('no edge', (reasons if v == 'no edge' else []) + failed)
        st.update({'dsr': xc.r(dsr), 'excess_over_cash': xc.r(excess), 'verdict': verdicts[arm][0],
                   'reasons': verdicts[arm][1]})
    winners = [a for a, (v, _) in verdicts.items() if v == 'edge']
    verdict = 'edge' if winners else 'no edge'
    xc.append_trials(EXPERIMENT, [{'config': {'arm': a}, 'window': 'forward', 'days': s.get('days'), 'cagr': s.get('cagr'),
                                   'sharpe': s.get('sharpe'), 'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'),
                                   'sr_per_period': s.get('sr_per_period')} for a, s in stats.items()], start, end,
                     inputs={'funding': funding, 'daily': daily, 'books': books, 'mismatches': bad, 'cash': cash},
                     provenance=provenance)
    line = '; '.join(f"{a}: {xc.r(s.get('ann_return'))}/yr net, excess {s.get('excess_over_cash')}, Sharpe "
                     f"{xc.r(s.get('sharpe'), 2)}, {s['verdict']}" for a, s in stats.items())
    res = {**{k: v for k, v in _load().items() if k == 'dev_replay'},
           'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': verdict, 'edge_arms': winners,
           'contaminated': bool(previous and previous.get('holdout')) or early,
           'previous_holdouts': xc.previous_holdouts(previous),
           'summary': {'verdict_reason': f"forward {start}..{end}: " + (f"edge in {', '.join(winners)}" if winners
                                                                        else 'no arm cleared every bar'),
                       'bar': f'>= {EXCESS_BAR:.0%}/yr over the 13-week T-bill plus the registry bar (DSR over 2 trials)'},
           'rules': {'selected': ','.join(winners) or None},
           'holdout': {'selected': {'summary_line': line, 'arms': stats, 'early_look': early},
                       'window': [start, end], 'cash_rate': cash, 'recorder_mismatches': bad[:50],
                       'half_spreads_from': 'recorder' if books else 'fallback (no recorder files given)'},
           'prints': len(funding), 'days': len(daily)}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    print(f'{EXPERIMENT}: {verdict}; {line}')
    return res


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--replay', action='store_true', help='dev mechanics replay (not evidence)')
    mode.add_argument('--look', action='store_true', help='the one forward look, on or after the pinned end')
    ap.add_argument('--live-dir', help="a copy of LAB_LIVE_DIR holding the recorder's hl_carry/ files")
    ap.add_argument('--force', action='store_true', help='a second or early look (recorded; an early look fails)')
    args = ap.parse_args(argv)
    if args.look:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    if args.replay:
        replay_main()
    else:
        look_main(args.live_dir, args.force)


if __name__ == '__main__':
    main(sys.argv[1:])

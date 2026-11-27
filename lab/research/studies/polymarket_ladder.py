"""Monotonicity arbitrage on Polymarket date and threshold ladders (Saguillo et al. 2025, arXiv 2508.03474).

    python -m lab.research.studies.polymarket_ladder              # development window only (appends the 8 trials)
    python -m lab.research.studies.polymarket_ladder --holdout    # the one holdout look of the dev-selected rule
                                                                  # (refused once done; --force: contaminated re-run)

Experiment ``lab/experiments/polymarket-ladder-monotonicity-arb.toml`` (pre-registered 2026-11-15, QUEUE row 74). Data
only (ADR 0026): no key, no order, no signing.

A nested market (an earlier date, a higher "above" threshold) can only resolve YES if the wider one does, so YES on the
wider market plus NO on the nested one pays at least $1. When the nested YES bid is above the wider YES ask, the pair
costs less than $1. The matcher (``ladders``) reads gamma titles; each adjacent pair becomes a two-leg pseudo-event
(the wider YES and the nested NO) priced, confirmed and scored by row 73's code (``polymarket_negrisk.scan``), whose
YES-set arithmetic is exactly this pair's: cost = both asks + 1c each + fees, guaranteed payout $1.
"""
from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.research.studies import polymarket_negrisk as nr
from lab.research.studies.kalshi_maker import CASH_SPREAD
from lab.research.studies.polymarket_smart_money import _read, _ts, _write

EXPERIMENT = 'polymarket-ladder-monotonicity-arb'
STUDY = 'polymarket_ladder'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = nr.CACHE
MONTHS = {m: i + 1 for i, m in enumerate(('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct',
                                         'nov', 'dec'))}
DATE = re.compile(r'^\s*(?:by\s+)?([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\s*\??\s*$', re.I)
NUMBER = re.compile(r'(\d[\d,]*(?:\.\d+)?)\s*([kmb](?![a-z]))?', re.I)
RANGE = re.compile(r'\d\s*(?:-|–|to\b)\s*\$?\d|\bbetween\b', re.I)
UP = re.compile(r'\d\s*[kmb%]?\+|↑|>|≥|\b(?:above|over|more than|at least|or more|higher|reach(?:es)?|hits?|exceeds?)\b', re.I)
DOWN = re.compile(r'↓|<|≤|\b(?:below|under|less than|lower|dips?|falls?|drops?)\b', re.I)
SCALE = {'k': 1e3, 'm': 1e6, 'b': 1e9}


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f, g = exp.fixed, exp.grid
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'ladders': list(g['ladder']),
            'lookbacks': [int(x) for x in g['lookback_minutes']], 'edges': [float(x) for x in g['min_edge']],
            'fill': int(f['fill_minutes']) * nr.MINUTE, 'slippage': float(f['slippage']),
            'min_volume': float(f['min_volume']), 'max_volume': float(f['max_volume']),
            'min_trades': int(f['min_trades']), 'min_events': int(f['min_events']),
            'min_capacity': float(f['min_capacity_usd_year'])}


# ---------------------------------------------------------------- reads

def events(refresh: bool = False) -> list[dict]:
    """Every closed non-negRisk event with >= 2 markets ending 2025-01-01..2026-11-14 with volume >= $10k."""
    path = CACHE / 'ladder_events.json.gz'
    cached = None if refresh else _read(path)
    if cached is not None:
        return cached
    part = CACHE / 'ladder_events.partial.json.gz'
    state = _read(part) or {'out': [], 'cursor': None, 'pages': 0}
    out, cursor, pages = state['out'], state['cursor'], state['pages']
    while True:
        params = {'closed': 'true', 'limit': nr.EVENT_PAGE, 'volume_min': 10000, 'end_date_min': nr.END_MIN,
                  'end_date_max': nr.END_MAX}
        page = nr.get(nr.EVENTS, params | ({'after_cursor': cursor} if cursor else {}))
        for e in page.get('events') or []:
            ms = e.get('markets') or []
            if e.get('negRisk') or len(ms) < 2:
                continue
            out.append({'id': str(e['id']), 'volume': float(e.get('volume') or 0),
                        'tags': [t.get('slug') for t in e.get('tags') or []],
                        'markets': [{'cid': m.get('conditionId'), 'question': m.get('question') or '',
                                     'title': m.get('groupItemTitle') or '', 'order': m.get('groupItemThreshold'),
                                     'created': m.get('createdAt'), 'closed': m.get('closedTime'),
                                     'prices': m.get('outcomePrices'), 'fees_enabled': bool(m.get('feesEnabled')),
                                     'fee_rate': float((m.get('feeSchedule') or {}).get('rate') or 0.0)}
                                    for m in ms]})
        cursor, pages = page.get('next_cursor'), pages + 1
        if not cursor or not page.get('events'):
            break
        if pages % 100 == 0:
            _write(part, {'out': out, 'cursor': cursor, 'pages': pages})
            print(f'ladder events: {pages} pages, {len(out)} multi-market so far', flush=True)
    _write(path, out)
    part.unlink(missing_ok=True)
    return out


# ---------------------------------------------------------------- the matcher

def _order(m: dict, i: int) -> tuple:
    try:
        return int(m.get('order')), i
    except (TypeError, ValueError):
        return 10 ** 9, i


def date_values(markets: list[dict], first_year: int) -> list[date] | None:
    """Each title's date, in display order, years filled forward; None unless all parse and strictly increase."""
    out, year, prev = [], first_year, None
    for m in markets:
        if ' by ' not in f" {m['question'].lower()} ":
            return None
        g = DATE.match(m['title'])
        if not g or g.group(1)[:3].lower() not in MONTHS:
            return None
        mon, day = MONTHS[g.group(1)[:3].lower()], int(g.group(2))
        try:
            if g.group(3):
                year = int(g.group(3))
                d = date(year, mon, day)
            else:
                d = date(year, mon, day)
                if prev and d <= prev:
                    year += 1
                    d = date(year, mon, day)
        except ValueError:
            return None
        if prev and d <= prev:
            return None
        out.append(d)
        prev = d
    return out


def threshold(m: dict) -> tuple[str, str, float] | None:
    """(template, direction, value) of a threshold title, or None."""
    t = m['title']
    nums = NUMBER.findall(t)
    if len(nums) != 1 or RANGE.search(t):
        return None
    num, suffix = nums[0]
    value = float(num.replace(',', '')) * SCALE.get(suffix.lower(), 1.0)
    template = NUMBER.sub('#', t, count=1).strip()
    for text in (t, m['question']):
        up, down = bool(UP.search(text)), bool(DOWN.search(text))
        if up != down:
            return template, 'up' if up else 'down', value
        if up and down:
            return None
    return None


def ladders(markets: list[dict], first_year: int) -> list[tuple[str, list[int]]]:
    """(kind, market indices from wider-to-nested-adjacent order) for each ladder of one event: a date ladder sorted
    by date (nested first), a threshold ladder per (template, direction) sorted so each market nests in the next."""
    idx = sorted(range(len(markets)), key=lambda i: _order(markets[i], i))
    dates = date_values([markets[i] for i in idx], first_year)
    if dates:
        return [('date', [i for _, i in sorted(zip(dates, idx))])]
    groups: dict[tuple[str, str], list[tuple[float, int]]] = {}
    for i in idx:
        th = threshold(markets[i])
        if th:
            groups.setdefault(th[:2], []).append((th[2], i))
    out = []
    for (_, direction), xs in sorted(groups.items()):
        vals = [v for v, _ in xs]
        if len(xs) < 2 or len(set(vals)) != len(vals):
            continue
        xs = sorted(xs, reverse=direction == 'up')            # nested first: the highest 'above', the lowest 'below'
        out.append(('threshold', [i for _, i in xs]))
    return out


def pairs(evs: list[dict], min_volume: float, max_volume: float) -> list[dict]:
    """Adjacent (wider, nested) pairs of every ladder in the universe, each a two-leg pseudo-event for ``nr.scan``:
    leg 0 the wider market's YES, leg 1 the nested market's NO (its payout 1 - yes)."""
    out = []
    for e in evs:
        if not min_volume <= e['volume'] <= max_volume:
            continue
        legs = []
        for m in e['markets']:
            y = nr._yes_price(m['prices'])
            if y is None or not m['cid'] or not m['created'] or not m['closed']:
                legs = None
                break
            legs.append({'cid': m['cid'], 'created': _ts(m['created']), 'closed': _ts(m['closed']), 'yes': y,
                         'rate': nr.stressed_rate(m['fee_rate'], m['fees_enabled'], e['tags']),
                         'own_rate': m['fee_rate'] if m['fees_enabled'] else 0.0})
        if not legs:
            continue
        first_year = datetime.fromtimestamp(min(x['created'] for x in legs), timezone.utc).year
        cat = next((t for t in e['tags'] if t in nr.CATEGORY_RATES), 'unknown')
        for kind, order in ladders(e['markets'], first_year):
            for n, w in zip(order, order[1:]):
                wide, nested = legs[w], legs[n]
                pseudo = [wide, nested | {'yes': 1 - nested['yes']}]
                out.append({'id': e['id'], 'pair': f"{e['id']}:{w}:{n}", 'ladder': kind, 'category': cat,
                            'volume': e['volume'], 'legs': pseudo, 'cids': (wide['cid'], nested['cid']),
                            'broken': nested['yes'] == 1.0 and wide['yes'] == 0.0,
                            'start': max(x['created'] for x in pseudo), 'end': max(x['closed'] for x in pseudo)})
    return out


def pair_quotes(q: pd.DataFrame, cids: tuple[str, str], legs: list[dict]) -> pd.DataFrame:
    """The pair's quotes as the pseudo-event's YES asks: the wider market's YES asks (leg 0) and the nested market's
    YES bids as its NO asks, 1 - bid (leg 1). ``q`` is ``nr.quotes`` over the event's markets."""
    index = {x['cid']: i for i, x in enumerate(legs)}
    w, n = index[cids[0]], index[cids[1]]
    a = q[(q['leg'] == w) & (q['kind'] == 1)].assign(leg=0)
    b = q[(q['leg'] == n) & (q['kind'] == -1)].assign(leg=1, kind=1)
    b['px'] = 1 - b['px']
    return pd.concat([a, b]).sort_values('ts', kind='stable').reset_index(drop=True)


# ---------------------------------------------------------------- build and score

def rules(cfg: dict) -> list[dict]:
    return [{'ladder': k, 'lookback_minutes': lb, 'min_edge': me}
            for k in cfg['ladders'] for lb in cfg['lookbacks'] for me in cfg['edges']]


def collect(window_days: list[str], cfg: dict, rule_list: list[dict], workers: int = 8) -> tuple[dict, dict, dict]:
    """As ``nr.collect``, per ladder pair: one event's tape in memory per worker, cut at the window's end plus a fill."""
    lo, hi = nr._epoch(window_days[0]), nr._epoch(window_days[1], end=True)
    every = events()
    ps = [p for p in pairs(every, cfg['min_volume'], cfg['max_volume']) if nr.live_in(p, (lo, hi))]
    by_event: dict[str, list[dict]] = {}
    for p in ps:
        by_event.setdefault(p['id'], []).append(p)
    markets = {e['id']: [{'cid': m['cid']} for m in e['markets']] for e in every if e['id'] in by_event}

    def work(eid):
        rows = nr.event_tape(eid)
        if rows is None:
            return None
        q = nr.quotes(rows, markets[eid])
        q = q[q['ts'] < hi + cfg['fill']].reset_index(drop=True)
        per = {}
        for p in by_event[eid]:
            pq = pair_quotes(q, p['cids'], markets[eid])
            for v, kw in nr.VARIANTS.items():
                for i, r in enumerate(rule_list):
                    if r['ladder'] == p['ladder']:
                        per.setdefault((v, i), []).append(
                            nr.scan(p, pq, 'yes', r['lookback_minutes'], r['min_edge'], (lo, hi), cfg['fill'],
                                    kw.get('slippage', cfg['slippage']), own_fee=kw.get('own_fee', False),
                                    at_quote=kw.get('at_quote', False)))
        return len(q), registry.input_fingerprint({'quotes': q}), per

    acc = {(v, i): ([], {'flags': 0, 'unconfirmed': 0}) for v in nr.VARIANTS for i in range(len(rule_list))}
    digests, unread, prints = {}, 0, 0
    with ThreadPoolExecutor(workers) as ex:
        for n, (eid, got) in enumerate(zip(by_event, ex.map(work, by_event)), 1):
            if n % 250 == 0:
                print(f'{STUDY}: {n}/{len(by_event)} events scanned', flush=True)
            if got is None:
                unread += 1
                continue
            k, digest, per = got
            prints, digests[eid] = prints + k, digest
            for key, results in per.items():
                for rows, counts in results:
                    acc[key][0].extend(rows)
                    acc[key][1]['flags'] += counts['flags']
                    acc[key][1]['unconfirmed'] += counts['unconfirmed']
    read = [p for p in ps if p['id'] in digests]
    sample = {'window': list(window_days), 'events': len(by_event), 'events_read': len(digests),
              'events_unread': unread, 'prints': prints, 'pairs': len(read),
              'pairs_by_ladder': {k: sum(p['ladder'] == k for p in read) for k in ('date', 'threshold')},
              'matcher_broken_share': (sum(p['broken'] for p in read) / len(read)) if read else None}
    return {k: (pd.DataFrame(rows), counts) for k, (rows, counts) in acc.items()}, sample, digests


def evaluate(scans: dict, rule_list: list[dict], window_days: list[str]) -> dict:
    years = nr._years(window_days)
    out = {v: [nr.stats(scans[v, i][0], r | scans[v, i][1], years) for i, r in enumerate(rule_list)]
           for v in nr.VARIANTS}
    out['by_category'] = [nr.stats(g, r | {'category': k}, years) for i, r in enumerate(rule_list)
                          for k, g in (scans['grid', i][0].groupby('category') if len(scans['grid', i][0]) else [])]
    return out


def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'ladder': g['ladder'], 'lookback_minutes': g['lookback_minutes'],
                                        'min_edge': g['min_edge']},
                             'start': window[0], 'end': window[1], 'trades': g['trades'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'roc_ann': g.get('roc_ann'), 'capacity_usd_year': g.get('capacity_usd_year')}
                            for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    grid = rules(cfg)
    scans, sample, digests = collect(cfg['dev'], cfg, grid)
    ev = evaluate(scans, grid, cfg['dev'])
    append_trials(ev['grid'], cfg['dev'], at, nr._inputs(digests, sample), provenance)
    sel = nr.select(ev['grid'], cfg)
    passed = nr.dev_bar(sel)
    reason = 'Development window only; the holdout has not been looked at. ' + (
        f"Dev-selected rule: {sel['ladder']} ladders, quotes <= {sel['lookback_minutes']} min old, edge >= "
        f"{100 * sel['min_edge']:.1f}c: {sel['trades']} confirmed pairs / {sel['events']} events, "
        f"{100 * sel.get('mean_pnl', 0):+.2f}c per pair, event t {sel.get('t_event', float('nan')):.2f}"
        + ('' if passed else '; FAIL on dev: below the develop bar (net > 0 and event t >= 2), no holdout look')
        + '.' if sel else 'FAIL on dev: no rule reached the minimum confirmed pairs and events.')
    return {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample},
            'rules': {**ev, 'selected': sel, 'dev_bar': passed}, 'summary': {'verdict_reason': reason},
            'holdout': None, 'verdict': None if passed else 'no edge'}


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    rs = res.get('rules') or {}
    sel = rs.get('selected')
    if not sel or not rs.get('dev_bar'):
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule cleared the develop bar; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    grid = rules(cfg)
    scans, sample, digests = collect(cfg['holdout'], cfg, grid)
    diag = evaluate(scans, grid, cfg['holdout'])
    hold = diag['grid'][grid.index({k: sel[k] for k in ('ladder', 'lookback_minutes', 'min_edge')})]
    append_trials([hold], cfg['holdout'], at, nr._inputs(digests, sample), provenance)
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = nr.verdict(hold, cash, cfg)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD,
                      'cash_reason': cash_err, 'diagnostics': diag}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why.replace('per set', 'per pair') + (
        ' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


# ---------------------------------------------------------------- report

def _row(g: dict) -> str:
    return nr._row(g | {'side': g['ladder']})


def _table(title: str, rows: list[dict]) -> list[str]:
    return ['', f'## {title}', '', nr.HEAD[0].replace('| side |', '| ladder |'), nr.HEAD[1], *[_row(g) for g in rows]]


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    r = res['rules']
    broken = '—' if d['matcher_broken_share'] is None else f"{d['matcher_broken_share']:.1%}"
    lines = ['# Monotonicity arbitrage on Polymarket date and threshold ladders', '',
             f"**{res['summary']['verdict_reason']}**", '',
             f"Data: {d['events_read']} of {d['events']} closed ladder events live in the dev window "
             f"{d['window'][0]}..{d['window'][1]}: {d['pairs']} adjacent pairs ({d['pairs_by_ladder']['date']} date, "
             f"{d['pairs_by_ladder']['threshold']} threshold), {d['prints']} taker prints; {d['events_unread']} tapes "
             f"unreadable. Matcher error rate (pairs whose resolution broke monotonicity): {broken}.", '',
             "Costs: the wider market's YES and the nested market's NO, each at its confirming print + 1c and the "
             "taker fee rate x P(1-P) at the larger of the market's own rate and its category's. Capital is locked to "
             'the later close. A pair is confirmed only when both legs print on the same side within 15 minutes after '
             'the decision.']
    lines += _table('Rules on the development window (every row is a trial)', r['grid'])
    lines += _table("With each market's own recorded fee (diagnostic)", r['own_fee'])
    lines += _table('Without slippage (diagnostic)', r['no_slippage'])
    lines += _table('At the decision quotes, unconfirmed (diagnostic upper bound, not executable)', r['at_quote'])
    lines += _table('By category (dev, diagnostic)', r['by_category'])
    h = res.get('holdout')
    if h:
        hd = res['sample']['holdout']
        cash = '—' if h['cash_rate'] is None else f"{h['cash_rate']:.2%}, cash bar {h['cash_bar']:.2%}"
        lines += ['', '## Holdout (one look)', '', f"Window {hd['window'][0]}..{hd['window'][1]}: {hd['pairs']} pairs. "
                  f"Mean 13-week T-bill {cash}.", '', *_table('Selected rule', [h['selected']])[3:]]
        lines += _table('Every rule on the holdout (diagnostic, not trials)', h['diagnostics']['grid'])
    lines += ['', '## Caveats', '',
              '- Prints are not a book: a confirming print shows the price traded, not that it was still there for us.',
              '- The matcher reads titles; a pair it gets wrong is priced at its true resolution, so it shows as loss.',
              '- Only events that have closed are in the universe, as every resolution study must.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.polymarket_ladder')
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

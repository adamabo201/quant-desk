"""Probability scoring for the desk's forecasts: Brier and its Murphy decomposition, log score, reliability bins,
skill against the market, and the edge a forecast leaves after Kalshi or Polymarket fees.

Pure functions over ``(probability, outcome)`` pairs, outcome 0 or 1; nothing here reads a file or the network.
``lab.predmarkets.forecast_review.track_record`` serves ``score(...)`` over the settled forecasts beside its counts.

Decomposition (Murphy 1973), with forecasts grouped into ``bins`` equal-width bins on [0, 1]:
    ``reliability`` = sum_k n_k (p_k - o_k)^2 / N  (lower is better calibrated; p_k, o_k the bin's mean forecast and
        outcome rate), ``resolution`` = sum_k n_k (o_k - o)^2 / N (higher separates outcomes better), ``uncertainty``
        = o (1 - o). ``brier = reliability - resolution + uncertainty + within_bin``: ``within_bin`` is the spread of
        forecasts inside a bin (Stephenson et al. 2008), zero when each bin holds one forecast value, so the identity
        is exact and served, never assumed.
Log score: the mean of ``-ln(p)`` on what happened, ``p`` clipped to ``[EPS, 1 - EPS]`` so a 0 or 1 that missed costs
a finite, large penalty rather than infinity.
Skill: ``1 - brier / brier_market`` over pairs scored both ways (positive beats the market's price).
Edge: buying YES at the ask is worth ``p - ask - fee(ask)`` per contract, NO at ``1 - bid`` is worth
``(1 - p) - (1 - bid) - fee(1 - bid)``; ``edge`` picks the better side, or none when neither is positive.
"""
from __future__ import annotations

import math
import random
from collections.abc import Iterable
from datetime import date, timedelta

from lab.predmarkets import kalshi

EPS = 1e-4
BINS = 10
MIN_SCORED = 1


def _pairs(pairs: Iterable) -> list[tuple[float, float]]:
    """Valid (p, o) pairs: p a finite number in [0, 1], o exactly 0 or 1; booleans and anything else are dropped."""
    out = []
    for item in pairs or ():
        try:
            p, o = item
        except (TypeError, ValueError):
            continue
        if isinstance(p, bool) or isinstance(o, bool) or not isinstance(p, (int, float)) or not isinstance(o, (int, float)):
            continue
        if math.isfinite(p) and 0 <= p <= 1 and o in (0, 1):
            out.append((float(p), float(o)))
    return out


def brier(p: float, o: float) -> float:
    return (p - o) ** 2


def log_loss(p: float, o: float, eps: float = EPS) -> float:
    q = min(max(p, eps), 1 - eps)
    return -math.log(q if o == 1 else 1 - q)


def _bin(p: float, bins: int) -> int:
    return min(int(p * bins), bins - 1)


def reliability_table(pairs: Iterable, bins: int = BINS) -> list[dict]:
    """One row per non-empty bin: its range, count, mean forecast and outcome rate (the reliability diagram)."""
    groups: dict[int, list[tuple[float, float]]] = {}
    for p, o in _pairs(pairs):
        groups.setdefault(_bin(p, bins), []).append((p, o))
    rows = []
    for k in sorted(groups):
        g = groups[k]
        rows.append({'bin': [round(k / bins, 6), round((k + 1) / bins, 6)], 'n': len(g),
                     'mean_p': sum(p for p, _ in g) / len(g), 'rate': sum(o for _, o in g) / len(g)})
    return rows


def decompose(pairs: Iterable, bins: int = BINS) -> dict | None:
    """Brier, its Murphy parts and the log score (module doc); None with fewer than ``MIN_SCORED`` valid pairs."""
    ps = _pairs(pairs)
    n = len(ps)
    if n < MIN_SCORED:
        return None
    bs = sum(brier(p, o) for p, o in ps) / n
    base = sum(o for _, o in ps) / n
    table = reliability_table(ps, bins)
    rel = sum(r['n'] * (r['mean_p'] - r['rate']) ** 2 for r in table) / n
    res = sum(r['n'] * (r['rate'] - base) ** 2 for r in table) / n
    unc = base * (1 - base)
    return {'n': n, 'brier': bs, 'reliability': rel, 'resolution': res, 'uncertainty': unc,
            'within_bin': bs - (rel - res + unc), 'log_score': sum(log_loss(p, o) for p, o in ps) / n,
            'base_rate': base, 'bins': bins, 'table': table}


def skill(forecast_pairs: Iterable, market_pairs: Iterable) -> dict | None:
    """Brier skill of a forecast against the market's price on the same events: ``1 - BS / BS_market``. The two lists
    pair by position (same event, same outcome); a pair either side cannot score is dropped from both."""
    both = [(f, m) for f, m in zip(forecast_pairs or (), market_pairs or ())
            if _pairs([f]) and _pairs([m]) and f[1] == m[1]]
    if not both:
        return None
    bs = sum(brier(*f) for f, _ in both) / len(both)
    bm = sum(brier(*m) for _, m in both) / len(both)
    return {'n': len(both), 'brier': bs, 'brier_market': bm, 'skill': None if bm == 0 else 1 - bs / bm,
            'wins': sum(brier(*f) < brier(*m) for f, m in both)}


def fee(price: float, contracts: float = 1, venue: str = 'kalshi', *, maker: bool = False,
        multiplier: float = 1.0, fee_type: str = 'quadratic', polymarket_bps: float = 0.0) -> float:
    """The fee for ``contracts`` bought at ``price``: Kalshi's schedule (``lab.predmarkets.kalshi``), or Polymarket's per-market
    taker rate on ``min(P, 1 - P)`` (0 by default: most Polymarket markets charge none)."""
    if venue == 'kalshi':
        return kalshi.maker_fee(price, contracts, multiplier, fee_type) if maker else kalshi.taker_fee(price, contracts, multiplier)
    if venue == 'polymarket':
        return 0.0 if maker or polymarket_bps <= 0 else kalshi.ceil_fee(contracts * polymarket_bps / 1e4 * min(price, 1 - price))
    raise ValueError(f'unknown venue {venue!r}')


def edge(p: float, bid: float | None, ask: float | None, venue: str = 'kalshi', contracts: int = 1, **fee_kw) -> dict:
    """The better side to take at the touch given probability ``p``, per contract, after the fee (module doc)."""
    out = {'p': p, 'bid': bid, 'ask': ask, 'side': None, 'edge': None, 'yes': None, 'no': None}
    if not (isinstance(p, (int, float)) and math.isfinite(p) and 0 <= p <= 1):
        return out | {'reason': 'no probability'}
    if ask is not None and 0 < ask < 1:
        out['yes'] = p - ask - fee(ask, contracts, venue, **fee_kw) / contracts
    if bid is not None and 0 < bid < 1:
        no_price = 1 - bid
        out['no'] = (1 - p) - no_price - fee(no_price, contracts, venue, **fee_kw) / contracts
    cands = [(v, s) for s, v in (('yes', out['yes']), ('no', out['no'])) if v is not None]
    if not cands:
        return out | {'reason': 'no two-sided price'}
    best, side = max(cands)
    if best <= 0:
        return out | {'edge': best, 'reason': 'no side clears the fee'}
    return out | {'side': side, 'edge': best}


def realized(trades: Iterable[dict], venue: str = 'kalshi') -> dict:
    """What the ``edge`` rule would have made on settled events: each trade ``{p, bid, ask, outcome}``, one contract
    at the touch on the side ``edge`` picks, net of the fee. ``mean`` per contract, ``t`` its t-statistic."""
    pnl = []
    for t in trades or ():
        e = edge(t.get('p'), t.get('bid'), t.get('ask'), venue)
        o = t.get('outcome')
        if e['side'] is None or o not in (0, 1):
            continue
        price = t['ask'] if e['side'] == 'yes' else 1 - t['bid']
        won = o == 1 if e['side'] == 'yes' else o == 0
        pnl.append((1.0 if won else 0.0) - price - fee(price, 1, venue))
    n = len(pnl)
    if not n:
        return {'n': 0, 'mean': None, 't': None, 'total': 0.0}
    mean = sum(pnl) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in pnl) / (n - 1)) if n > 1 else None
    return {'n': n, 'mean': mean, 'total': sum(pnl), 't': mean / (sd / math.sqrt(n)) if sd else None}


def score(rows: Iterable[dict]) -> dict:
    """The forecast track record's scoring block from settled rows: ``probability`` (a stored Brier cannot be turned
    back into one), ``outcome`` and, when stored, the market's probability when the forecast was written
    (``market_at_forecast``, the forecasts' own field)."""
    rows = [r for r in rows or () if isinstance(r, dict) and r.get('outcome') in (0, 1, 0.0, 1.0)]
    ai = [(r.get('probability'), r['outcome']) for r in rows]
    mk = [(r.get('market_at_forecast'), r['outcome']) for r in rows]
    return {'decomposition': decompose(ai), 'vs_market': skill(ai, mk)}


# E8, the headline AI measurement, fixed in lab/research/studies/ai_calibration_preregistration.md before any record
# in its window was seen. Every (probability, Kalshi mid) pair a forecast held is in its ``history``
# (ops/jobs/forecaster.py ``log_pair``: seed, set, move; a retire is logged and not scored). Per pair
# ``d = (p - o)^2 - (m - o)^2``; per ticker the mean over its pairs, so each ticker weighs one; then the mean over
# tickers, the skill score and a bootstrap that resamples whole families.
E8_START = '2026-11-20'                    # earliest window start; later if history starts later (``window_start``)
E8_LOOKS = ('2027-01-15', '2027-02-16')    # each look reads tickers settled before its date, at 2.5% one-sided
E8_EFFECTS = (0.02, 0.01)                  # planning bounds for the "events needed" line, not plausible effects
E8_MIN_N, E8_MIN_CLUSTERS = 50, 20         # under either floor a look ends "insufficient"
E8_DRAWS, E8_SEED = 10_000, 2801
PLAN_SD, PLAN_MIN = 0.12, 20               # planning SD of d until PLAN_MIN tickers give an observed one (looks only)
Z_PLAN = 1.959964 + 0.841621               # one-sided 2.5% and 80% power
SCORED = ('seed', 'set', 'move')
# Related series share news and settle together, so they are one family (longest prefix first, else the series).
FAMILY_GROUPS = {'KXCPI': 'cpi', 'KXPCE': 'pce', 'KXFED': 'fed', 'KXRATECUT': 'fed', 'KXHIGH': 'temperature',
                 'KXLOW': 'temperature', 'KXGDP': 'gdp', 'KXPAYROLL': 'jobs', 'KXJOBS': 'jobs', 'KXU3': 'jobs',
                 'KXUNEMP': 'jobs', 'KXJOBLESS': 'jobs', 'KXGAS': 'gas', 'KXAAAGAS': 'gas'}


def family(market) -> str:
    """The family a ticker is clustered by: its group in ``FAMILY_GROUPS``, else its series (before the first ``-``)."""
    series = str(market or '').split('-', 1)[0] or 'unknown'
    for prefix in sorted(FAMILY_GROUPS, key=len, reverse=True):
        if series.startswith(prefix):
            return FAMILY_GROUPS[prefix]
    return series


def _history(r: dict) -> list[dict]:
    h = r.get('history')
    return [e for e in h if isinstance(e, dict)] if isinstance(h, list) else []


def window_start(rows: Iterable[dict]) -> str | None:
    """The day the window opens: ``E8_START``, or the day after the first history entry (production records every
    pair from then) if later; None before any."""
    seeds = [str(e['at'])[:10] for r in rows or () if isinstance(r, dict) for e in _history(r) if e.get('at')]
    if not seeds:
        return None
    after = (date.fromisoformat(min(seeds)) + timedelta(days=1)).isoformat()
    return max(E8_START, after)


def in_window(rows: Iterable[dict], start: str = E8_START, end: str | None = None) -> list[dict]:
    """Rows whose ``settled_at`` day is on or after ``start`` and, with ``end``, before it."""
    out = []
    for r in rows or ():
        day = str(r.get('settled_at') or '')[:10] if isinstance(r, dict) else ''
        if day and day >= start and (end is None or day < end):
            out.append(r)
    return out


def _first_rows(rows: Iterable[dict]) -> tuple[dict[str, dict], int]:
    """E8's dedupe: rows with an outcome of 0 or 1, one per market ticker, the first writer's (earliest first history
    entry); and how many duplicates that dropped."""
    first: dict[str, tuple[str, dict]] = {}
    dup = 0
    for r in rows or ():
        if not isinstance(r, dict) or isinstance(r.get('outcome'), bool) or r.get('outcome') not in (0, 1):
            continue
        at = min((str(e['at']) for e in _history(r) if e.get('at')), default='~')
        key = str(r.get('market') or r.get('id'))
        if key in first:
            dup += 1
            if at >= first[key][0]:
                continue
        first[key] = (at, r)
    return {k: r for k, (_, r) in first.items()}, dup


def _scored(r: dict) -> list[dict]:
    """A row's scoreable history entries: a ``SCORED`` action with a probability and a mid in [0, 1]."""
    o = r['outcome']
    return [e for e in _history(r) if e.get('action') in SCORED and _pairs([(e.get('p'), o)]) and _pairs([(e.get('mid'), o)])]


def tickers(rows: Iterable[dict]) -> dict:
    """The event set: rows with an outcome (status settled or retired), one per market ticker, the first writer's
    (earliest first history entry). ``{'events': [(family, mean BS_ai, mean BS_market, version)], 'duplicates',
    'no_history'}``; a ticker with no scoreable pair is ``no_history``, never scored from its last stored pair."""
    first, dup = _first_rows(rows)
    events, none = [], 0
    for key, r in first.items():
        o = r['outcome']
        pairs = [(e.get('p'), e.get('mid')) for e in _scored(r)]
        if not pairs:
            none += 1
            continue
        events.append((family(key), sum(brier(p, o) for p, _ in pairs) / len(pairs),
                       sum(brier(m, o) for _, m in pairs) / len(pairs),
                       f"{r.get('model') or '?'}@{r.get('prompt_version') or '?'}"))
    return {'events': events, 'duplicates': dup, 'no_history': none}


def _needed(sd: float, deff: float, effects: tuple) -> dict:
    return {str(e): math.ceil((Z_PLAN * sd / e) ** 2 * deff) for e in effects}


def counts(rows: Iterable[dict], effects: tuple = E8_EFFECTS) -> dict:
    """What the weekly read may show between looks: tickers, families, versions, duplicates, rows with no history
    and the events still needed on the planning SD. No difference, interval or skill."""
    t = tickers(rows)
    n = len(t['events'])
    versions: dict[str, int] = {}
    for *_, v in t['events']:
        versions[v] = versions.get(v, 0) + 1
    needed = _needed(PLAN_SD, 1.0, effects)
    return {'n': n, 'clusters': len({e[0] for e in t['events']}), 'versions': versions,
            'duplicates': t['duplicates'], 'no_history': t['no_history'], 'needed': needed,
            'still_needed': {k: max(0, v - n) for k, v in needed.items()}, 'planning_sd': PLAN_SD}


def versus_market(rows: Iterable[dict], effects: tuple = E8_EFFECTS, draws: int = E8_DRAWS,
                  seed: int = E8_SEED) -> dict:
    """E8 at a look, over the rows its cutoff admits: ``counts`` plus the ``mean`` per-ticker d (negative beats the
    market), its 95% percentile ``ci`` from ``draws`` resamples of whole families (seeded), the ``skill`` score
    ``1 - sum BS / sum BS_market`` over tickers, the events ``needed`` on the observed SD and design effect once
    ``PLAN_MIN`` tickers are scored, and the ``verdict``."""
    rows = list(rows or ())
    out = counts(rows, effects) | {'mean': None, 'ci': None, 'skill': None}
    events = tickers(rows)['events']
    n = len(events)
    groups: dict[str, list[float]] = {}
    for fam, b_ai, b_m, _ in events:
        groups.setdefault(fam, []).append(b_ai - b_m)
    boot_var = None
    if n:
        sum_ai, sum_m = sum(e[1] for e in events), sum(e[2] for e in events)
        out['mean'] = (sum_ai - sum_m) / n
        out['skill'] = 1 - sum_ai / sum_m if sum_m else None
        totals = [(sum(v), len(v)) for v in groups.values()]
        rng = random.Random(seed)
        boot = []
        for _ in range(draws):
            s = c = 0.0
            for _ in totals:
                a, b = totals[rng.randrange(len(totals))]
                s, c = s + a, c + b
            boot.append(s / c)
        boot.sort()
        out['ci'] = [boot[math.floor(0.025 * (draws - 1))], boot[math.ceil(0.975 * (draws - 1))]]
        mb = sum(boot) / draws
        boot_var = sum((x - mb) ** 2 for x in boot) / (draws - 1) if draws > 1 else None
    ds = [d for v in groups.values() for d in v]
    sd = math.sqrt(sum((d - out['mean']) ** 2 for d in ds) / (n - 1)) if n >= PLAN_MIN else 0.0
    if sd > 0:
        deff = max(1.0, boot_var * n / sd ** 2) if boot_var and len(groups) >= 5 else 1.0
        out['needed'] = _needed(sd, deff, effects)
        out['still_needed'] = {k: max(0, v - n) for k, v in out['needed'].items()}
        out['planning_sd'] = 'observed'
    out['verdict'] = verdict(out)
    return out


def verdict(res: dict) -> str:
    """What a look concludes from ``versus_market``'s result (the pre-registration's decision rule)."""
    if res.get('n', 0) < E8_MIN_N or res.get('clusters', 0) < E8_MIN_CLUSTERS or not res.get('ci'):
        return 'insufficient'
    lo, hi = res['ci']
    if hi < 0:
        return 'skill'
    if lo > 0:
        return 'worse than the market'
    return 'no skill'


# The blend measurement (lab/research/studies/ai_blend_preregistration.md, #2983): the raw forecast against a blend
# with the mid (``blended``) and a recalibrated forecast (``recalibrated``), the maps fitted once on outcomes E8 never
# scores (lab/research/studies/ai_blend.py) and frozen. Shadow only: nothing that trades reads ``q`` or ``r``.
BLEND_LOOK = '2027-03-01'                  # the one look, after E8's final look
BLEND_SEED = 2983
BLEND_CLIP = (0.01, 0.99)                  # inside a logit only; p, mid, q and r are Brier-scored as produced
BLEND_METHODS = ('blend', 'recalibration')


def logit(p: float) -> float:
    p = min(max(p, BLEND_CLIP[0]), BLEND_CLIP[1])
    return math.log(p / (1 - p))


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1 / (1 + math.exp(-x))
    e = math.exp(x)  # the other branch: exp(-x) overflows below about -709
    return e / (1 + e)


def blended(p: float, mid: float, w: float) -> float:
    """``q``: ``logit(q) = (1 - w) logit(mid) + w logit(p)`` (Ranjan & Gneiting 2010; Satopaa et al. 2014)."""
    return _sigmoid((1 - w) * logit(mid) + w * logit(p))


def recalibrated(p: float, alpha: float, beta: float) -> float:
    """``r``: ``logit(r) = alpha + beta logit(p)`` (Platt 1999)."""
    return _sigmoid(alpha + beta * logit(p))


def _tested(maps: dict) -> list[str]:
    return [m for m in BLEND_METHODS if (maps.get(m) or {}).get('tested')]


def versus_raw(rows: Iterable[dict], maps: dict, since: str, look: bool = False, draws: int = E8_DRAWS,
               seed: int = BLEND_SEED) -> dict:
    """The blend measurement over the rows its cutoff admits. ``maps``: the frozen fit (``{'blend': {'w', 'tested'},
    'recalibration': {'alpha', 'beta', 'tested'}}``); ``since``: the fit's commit time, ISO UTC. After E8's dedupe a
    ticker is in the window when its first scoreable pair is at or after ``since``; one with any earlier pair, in
    the kept row or in a duplicate writer's, is counted (``before_fit``), never scored. Always: the counts. With ``look``: per tested method the mean per-ticker
    ``d_raw = (x - o)^2 - (p - o)^2`` (negative beats the raw forecast), its percentile interval from ``draws``
    resamples of whole families (97.5% when both methods are tested, 95% for one), E8's statistic for ``x`` and for
    the raw forecast, and the ``verdict`` (``blend_verdict``); ``chosen`` is the method that may replace the raw one."""
    rows = list(rows or ())
    first, dup = _first_rows(rows)
    tested = _tested(maps)
    earliest: dict[str, str] = {}  # per ticker, over every writer's row: its first scoreable pair
    for r in rows:
        if isinstance(r, dict) and not isinstance(r.get('outcome'), bool) and r.get('outcome') in (0, 1):
            key = str(r.get('market') or r.get('id'))
            for e in _scored(r):
                earliest[key] = min(earliest.get(key, '~'), str(e.get('at') or ''))
    events, none, before = [], 0, 0
    for key, r in first.items():
        entries = _scored(r)
        if not entries:
            none += 1
            continue
        if earliest[key] < since:
            before += 1
            continue
        o, d = r['outcome'], {}
        for m in tested:
            f = maps[m]
            xs = [blended(e['p'], e['mid'], f['w']) if m == 'blend' else recalibrated(e['p'], f['alpha'], f['beta'])
                  for e in entries]
            d[m] = (sum(brier(x, o) - brier(e['p'], o) for x, e in zip(xs, entries)) / len(entries),
                    sum(brier(x, o) - brier(e['mid'], o) for x, e in zip(xs, entries)) / len(entries))
        events.append((family(key), d, sum(brier(e['p'], o) - brier(e['mid'], o) for e in entries) / len(entries)))
    n = len(events)
    out = {'n': n, 'clusters': len({e[0] for e in events}), 'duplicates': dup, 'no_history': none, 'before_fit': before,
           'tested': tested, 'look': None}
    if not look:
        return out
    tail = 0.0125 if len(tested) == 2 else 0.025
    res = {'raw_vs_mid': sum(e[2] for e in events) / n if n else None, 'interval': 1 - 2 * tail, 'methods': {}}
    for m in tested:
        groups: dict[str, list[float]] = {}
        for fam, d, _ in events:
            groups.setdefault(fam, []).append(d[m][0])
        totals = [(sum(v), len(v)) for v in groups.values()]
        ci = None
        if totals:
            rng = random.Random(seed)
            boot = []
            for _ in range(draws):
                s = c = 0.0
                for _ in totals:
                    a, b = totals[rng.randrange(len(totals))]
                    s, c = s + a, c + b
                boot.append(s / c)
            boot.sort()
            ci = [boot[math.floor(tail * (draws - 1))], boot[math.ceil((1 - tail) * (draws - 1))]]
        one = {'mean': sum(e[1][m][0] for e in events) / n if n else None, 'ci': ci,
               'vs_mid': sum(e[1][m][1] for e in events) / n if n else None}
        res['methods'][m] = one | {'verdict': blend_verdict(out, one, res['raw_vs_mid'])}
    passed = [m for m in tested if res['methods'][m]['verdict'] == 'may replace the raw forecast']
    res['chosen'] = passed[0] if passed else None  # the blend first: the simpler use of the market price
    return out | {'look': res}


def blend_verdict(counts_: dict, method: dict, raw_vs_mid: float | None) -> str:
    """The pre-registered bar for one method: E8's floors, an interval for ``d_raw`` wholly below 0, and an E8
    statistic no worse than the raw forecast's."""
    if counts_.get('n', 0) < E8_MIN_N or counts_.get('clusters', 0) < E8_MIN_CLUSTERS or not method.get('ci'):
        return 'insufficient'
    lo, hi = method['ci']
    if lo > 0:
        return 'worse than raw'
    if hi < 0 and method['vs_mid'] <= raw_vs_mid:
        return 'may replace the raw forecast'
    return 'no gain'

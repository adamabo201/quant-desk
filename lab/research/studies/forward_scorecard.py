"""The per-sleeve forward scorecard (E1, #2796), exactly as ``forward_scorecard_preregistration.md`` (#2821) fixes it.

    python -m lab.research.studies.forward_scorecard            # an interim read: counts only, any day
    python -m lab.research.studies.forward_scorecard --look     # the one look, on or after LOOK_ON, once

Inputs, all read-only: the research warehouse (ADR 0039, ``python -m lab.warehouse build --pull``): the valuation
records (``desk.records`` stream ``valuations``, the lines of ``valuations.jsonl``) and the fill counts
(``trading.fills_by_strategy``); or ``--live DIR`` for a ``valuations.jsonl`` read as ``fill_nav.read`` reads it. The
Alpaca per-day reconciliation verdicts (``--reconciliation DIR``, ``<LAB_LIVE_DIR>/reconciliation/<day>.json``,
pulled with a sha256 per file); the backtest predictions in ``lab/results/<name>.json``. At the look only: the declared
benchmark's closes (``lab.data.loaders.bars``), FRED DTB3 (``lab.research.drift.tbill``) and the replay
(``registry.simulate`` at the pinned configuration, never ``registry.holdout``).

* **Population.** ``live.passing()`` (imported, never edited) and the owned books ``tokenized-gap``, ``ai-ratings`` and
  ``ai-ideas``, plus any sleeve valued in the window; the treasury buffer and the options sleeve are excluded.
* **Pins.** The first interim read records each gate sleeve's selected configuration with its ``fill_nav``
  config hash and the commit; later reads keep it. A window valuation with another hash or tier ends the record there
  (a selection or verdict change), like a kill.
* **Trust** (``trust``) before any number: basis broker-confirmed (not seeded, no ``estimated_fees`` in the window),
  >= 90% of window sessions valued, >= 80% of window NYSE sessions clean in the Alpaca verdicts; a non-Alpaca sleeve
  needs its own venue's reconciliation (#2751), which does not exist yet.
* **Interim reads** give counts, the trust status and sessions still needed only (``interim``); figures are computed
  only by ``--look`` and only for a trusted sleeve without its own later look (ai-ratings, tokenized-gap).

The look is refused while ``lab/results/forward_scorecard.json`` says ``look``, or while a comparator does not cover
a trusted record (``look_gaps``: nothing is written). The local file is the only guard, so merge the look's results PR
before anything else runs this study.

Output: ``lab/results/forward_scorecard.json`` and ``.md``. Measurement only: no trial row, no holdout, no verdict, and
nothing here is read by the trader, the gate or the service.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.accounting import fill_nav, forward_benchmark
from lab.data import loaders as data
from lab.paths import REPO, WAREHOUSE
from lab.research import metrics, registry

STUDY = 'forward_scorecard'
PREREG = 'lab/research/studies/forward_scorecard_preregistration.md'
RESULTS = registry.RESULTS
FILE = f'{STUDY}.json'
MERGED = '2026-11-14'          # #2821 merged 2026-11-14 19:29 UTC; the window opens on the next NYSE session
END = '2027-03-31'
LOOK_ON = '2027-04-02'
LAGS = 5
MIN_OBS = 40
TRACK_T = 2.0
VALUED_MIN = 0.90
RECONCILED_MIN = 0.80
Z = 1.645
DECAY = (1.0, 0.5)
TBILLS = 'T-bills'
SESSIONS_PER_YEAR = 252
# Owned books: authority, benchmark, context series, and whether a later look of its own holds its figures back.
OWNED = {
    'tokenized-gap': {'authority': 'owner, 2026-11-07', 'benchmark': TBILLS, 'context': 'SPY',
                      'own_look': 'lab/research/studies/tokenized_gap_forward_preregistration.md'},
    'ai-ratings': {'authority': 'owner, ADR 0038', 'benchmark': 'SPY', 'context': None,
                   'own_look': 'lab/research/studies/ai_ratings_forward_preregistration.md'},
    'ai-ideas': {'authority': 'owner, ADR 0033/0035', 'benchmark': TBILLS, 'context': None, 'own_look': None},
}
EXCLUDED = frozenset({'treasury', 'options'})
WITHHELD = f'withheld until the one look on or after {LOOK_ON} (interim reads give counts only)'
FAT_TAILS = 'normal moments (g3 = 0, g4 = 3); fat tails make the true figure longer'
NOT_PINNED = "the window's first valuation is not the pinned configuration, so the replay configuration is unknown"
LEFT = 'left the live set (a verdict, selection or holdout_stale change): the record ends at its last valuation'


# ---------------------------------------------------------------- the window and the record

def _day(value) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat() if value else None
    except ValueError:
        return None


def sessions(start: str, end: str, crypto: bool = False) -> list[str]:
    """Expected valuation days, inclusive: NYSE sessions (``lab.calendars.nyse``), or every day for a daily book."""
    return forward_benchmark.sessions(start, end, crypto)


def first_session(after: str = MERGED) -> str:
    """The first NYSE session after the day ``after``."""
    d = date.fromisoformat(after)
    for _ in range(10):
        d += timedelta(days=1)
        if sessions(d.isoformat(), d.isoformat()):
            return d.isoformat()
    raise ValueError(f'no NYSE session within ten days of {after}')


def _epochs(rows: list[dict]) -> list[list[dict]]:
    out: list[list[dict]] = []
    for r in rows:
        if r.get('status') == 'inception' or not out:
            out.append([])
        out[-1].append(r)
    return out


def _placed(r: dict) -> str | None:
    """Where a record falls in time: its valuation date, else (a skipped session's record) the day it was written."""
    return _day(r.get('date')) or _day(r.get('at'))


def sleeve_record(records: list[dict], name: str, start: str, end: str = END, pin: dict | None = None,
                  pause: dict | None = None) -> dict:
    """The sleeve's window record: the epoch current at ``start`` (or the first one to start in the window), its dated
    points from its start (the later of ``start`` and the epoch's inception) to ``end``, one per valuation date (the
    last record wins), and why it ended early, if it did. A kill, a closed epoch or a pause (``pause``: its
    ``live.SLEEVE_PAUSES`` entry on the record's venue, or on every venue when it names none) ends it at that session,
    and a pause already in force before ``start`` ends it at the start with no sessions (#2930); a record
    with another venue, config hash or tier than the record's first (or the pin's) ends it before that session; so
    does a new inception (a new epoch is not part of this window). An undated record is placed by its ``at``."""
    rows = [r for r in records if isinstance(r, dict) and r.get('sleeve') == name]
    chosen, following = None, None
    for ep in _epochs(rows):
        if chosen is not None:
            following = ep
            break
        dated = [_day(r.get('date')) for r in ep if _day(r.get('date'))]
        if dated and dated[-1] >= start and dated[0] <= end:
            chosen = ep
    out = {'sleeve': name, 'start': None, 'end': None, 'ended': None, 'points': [], 'undated': 0, 'seeded': False,
           'estimated_fees': [], 'venues': [], 'config_hash': None, 'tier': None, 'session': None}
    if chosen is None:
        return out
    head = chosen[0]
    out['seeded'] = head.get('status') == 'inception' and str(head.get('reason') or '').startswith('seeded')
    inception_day = _day(head.get('date')) if head.get('status') == 'inception' else None
    out['start'] = max(start, inception_day) if inception_day else start
    points: dict[str, dict] = {}
    first = None
    for r in chosen:
        day, placed = _day(r.get('date')), _placed(r)
        if placed and placed < out['start']:
            continue
        if placed and placed > end:
            break
        cfg = (r.get('config') or {}).get('hash') if isinstance(r.get('config'), dict) else None
        key = (r.get('venue') or 'alpaca', cfg, r.get('tier'))
        if first is None:
            first = key
            if pin and (cfg, r.get('tier')) != (pin.get('hash'), pin.get('tier')):
                out['ended'] = (f"{NOT_PINNED}: config {cfg} tier {r.get('tier')}, pinned {pin.get('hash')} "
                                f"tier {pin.get('tier')}")
                break
        elif key != first:
            what = ('venue' if key[0] != first[0] else 'selected configuration' if key[1] != first[1] else 'tier')
            out['ended'] = f'{what} changed on {day or r.get("at")}: the record ends at the session before'
            break
        if not day:
            out['undated'] += 1
            continue
        estimated = [b for b in r.get('fee_basis') or [] if str(b).startswith('schedule')]
        if estimated:
            out['estimated_fees'].append([day, estimated])
        available = r.get('status') != 'unavailable' and r.get('fill_nav') is not None
        points[day] = {'date': day, 'nav': float(r['fill_nav']) if available else None, 'session': r.get('session')}
        if r.get('killed') or r.get('epoch_closed'):
            out['ended'] = f"{'killed' if r.get('killed') else 'epoch closed'} on {day}"
            break
    out['points'] = [points[d] for d in sorted(points)]
    if out['ended'] and out['ended'].startswith(NOT_PINNED):
        out['points'] = []
    venue = first[0] if first else None
    decided = _day((pause or {}).get('decided'))
    if (not out['ended'] and decided and decided <= end and venue
            and (pause or {}).get('venue') in (None, venue)):  # no venue: paused everywhere (live.sleeve_pause)
        if decided < out['start']:  # in force before the window opens (#2930): no window session is the sleeve's
            out['ended'] = f'paused on {decided} ({venue}), before the window starts on {out["start"]}'
            out['points'], out['start'] = [], None
        else:
            out['points'] = [p for p in out['points'] if p['date'] <= decided]
            out['ended'] = f'paused on {decided} ({venue})'
    born = _placed(following[0]) if following else None
    if not out['ended'] and born and born <= end:
        out['points'] = [p for p in out['points'] if p['date'] < born]
        out['ended'] = f'a new epoch starts on {born}: the record ends at the session before'
    if first:
        out['venues'], out['config_hash'], out['tier'] = [first[0]], first[1], first[2]
    if out['points']:
        out['end'] = out['points'][-1]['date'] if out['ended'] else None
        kinds = [p['session'] for p in out['points'] if p['session']]
        out['session'] = max(set(kinds), key=kinds.count) if kinds else None
    return out


def periods_per_year(rec: dict) -> int:
    """By the sleeve's own valuation schedule: 365 for a book valued daily (``session`` crypto), else 252."""
    return 365 if rec.get('session') == 'crypto' else SESSIONS_PER_YEAR


def observations(points: list[dict]) -> list[tuple[str, str, float]]:
    """``(d0, d1, r)`` between consecutive available fill-NAV valuations; an unavailable one in between moves no NAV,
    so the next span covers the gap as one observation."""
    out, prev = [], None
    for p in points:
        if p['nav'] is None:
            continue
        if prev is not None:
            out.append((prev['date'], p['date'], p['nav'] / prev['nav'] - 1))
        prev = p
    return out


# ---------------------------------------------------------------- trust

def trust(rec: dict, through: str, verdicts: dict[str, dict] | None) -> dict:
    """The pre-registered trust gate, from counts only. ``verdicts``: Alpaca per-day verdicts by day, or None when they
    were not read. Returns the counts, the basis, ``trusted`` and every reason it is not."""
    reasons = []
    start = rec.get('start')
    stop = rec.get('end') or through
    crypto = periods_per_year(rec) == 365
    expected = sessions(start, stop, crypto) if start and start <= stop else []
    nyse = sessions(start, stop) if start and start <= stop else []
    have = {p['date'] for p in rec['points'] if p['nav'] is not None}
    valued = sum(d in have for d in expected)
    basis = 'modelled' if rec['seeded'] or rec['estimated_fees'] else 'broker-confirmed'
    if rec['seeded']:
        reasons.append('basis modelled: the epoch current at the start is seeded')
    if rec['estimated_fees']:
        reasons.append(f"basis modelled: {len(rec['estimated_fees'])} window valuation(s) carry estimated fees")
    if not expected:
        reasons.append('no window session yet')
    elif valued / len(expected) < VALUED_MIN:
        reasons.append(f'{valued} of {len(expected)} window sessions valued, under {VALUED_MIN:.0%}')
    clean = None
    if any(v != 'alpaca' for v in rec['venues']):
        reasons.append(f"venue {','.join(rec['venues'])}: no reconciliation of that account exists yet (#2751)")
    elif verdicts is None:
        reasons.append('per-day reconciliation verdicts not read (not served yet, #2816)')
    elif nyse:
        clean = sum(bool((verdicts.get(d) or {}).get('clean') is True) for d in nyse)
        if clean / len(nyse) < RECONCILED_MIN:
            reasons.append(f'{clean} of {len(nyse)} window NYSE sessions reconciled clean, under {RECONCILED_MIN:.0%}')
    return {'basis': basis, 'trusted': not reasons, 'reasons': reasons, 'window_sessions': len(expected),
            'valued_sessions': valued, 'nyse_sessions': len(nyse), 'clean_sessions': clean,
            'observations': len(observations(rec['points'])), 'undated': rec['undated']}


# ---------------------------------------------------------------- predictions

def results_ppy(stress: dict) -> int | None:
    """The results file's own periods per year: (annual Sharpe / per-period Sharpe)^2, read as 252 or 365."""
    sr, ann = stress.get('sr_per_period'), stress.get('sharpe')
    if not sr or ann is None:
        return None
    k = (ann / sr) ** 2
    return min((SESSIONS_PER_YEAR, 365), key=lambda p: abs(p - k))


def min_trl(sr: float | None) -> float | None:
    """Bailey & Lopez de Prado (2012) minimum track record length in periods, normal moments, z = 1.645:
    ``1 + (1 + SR^2 / 2) x (z / SR)^2``. None at or below zero."""
    if sr is None or not math.isfinite(sr) or sr <= 0:
        return None
    return 1 + (1 + sr ** 2 / 2) * (Z / sr) ** 2


def prediction(result: dict | None, name: str) -> dict:
    """The backtest's stressed holdout figures, read (never copied into the pre-registration) from the results file."""
    stress = ((result or {}).get('holdout') or {}).get('stress') or {}
    if not stress:
        return {'source': None, 'reason': 'no prediction: no holdout result'}
    return {'source': f'lab/results/{name}.json holdout.stress', 'sr_per_period': stress.get('sr_per_period'),
            'periods_per_year': results_ppy(stress), 'max_dd': stress.get('max_dd'), 'vol': stress.get('vol'),
            'holdout_at': (result.get('holdout') or {}).get('at'), 'end': stress.get('end')}


def sessions_needed(pred: dict, valued: int, record_ppy: int = SESSIONS_PER_YEAR) -> dict:
    """Statistic 7, at 100% and 50% of the stored stressed Sharpe, in NYSE sessions (x 252 / the file's periods per
    year), minus valued sessions so far in the same units (a daily book's valued days x 252 / 365), floored at zero."""
    sr, ppy = pred.get('sr_per_period'), pred.get('periods_per_year')
    if not pred.get('source') or not ppy or min_trl(sr) is None:
        return {'reading': 'no prediction', 'basis': pred.get('reason') or 'stored Sharpe at or below zero'}
    out = {'basis': f"{pred['source']} sr_per_period {sr}, {FAT_TAILS}", 'units': 'NYSE sessions'}
    so_far = valued * SESSIONS_PER_YEAR / record_ppy
    for share in DECAY:
        need = min_trl(sr * share) * SESSIONS_PER_YEAR / ppy
        out[f'at_{round(share * 100)}pct'] = max(0, math.ceil(need - so_far))
    return out


# ---------------------------------------------------------------- statistics (the look only)

def span_close(close: pd.Series, d0: str, d1: str) -> float | None:
    """The comparator's return over a span: its last close on or before ``d1`` over its last on or before ``d0``."""
    s = close.dropna()
    a, b = s.loc[:pd.Timestamp(d0)], s.loc[:pd.Timestamp(d1)]
    if a.empty or b.empty:
        return None
    return float(b.iloc[-1] / a.iloc[-1] - 1)


def span_net(net: pd.Series, d0: str, d1: str) -> float | None:
    """A daily return series compounded over ``(d0, d1]``."""
    if net.empty or net.index.max() < pd.Timestamp(d1):
        return None
    s = net.loc[(net.index > pd.Timestamp(d0)) & (net.index <= pd.Timestamp(d1))]
    return float((1 + s.fillna(0.0)).prod() - 1)


def _chain(x) -> float:
    return float(np.prod(1 + np.asarray(x, dtype=float)) - 1)


def _t(x) -> float:
    return metrics.newey_west_t(pd.Series(np.asarray(x, dtype=float)), lags=LAGS)


def _ann_ratio(x, ppy: int) -> float | None:
    x = np.asarray(x, dtype=float)
    sd = x.std(ddof=1) if len(x) > 1 else 0.0
    return float(x.mean() / sd * math.sqrt(ppy)) if sd > 0 else None


def drawdown(navs) -> float:
    s = pd.Series(np.asarray(navs, dtype=float))
    return float((s / s.cummax() - 1).min()) if len(s) else 0.0


def tracking(r_live, r_replay, ppy: int) -> dict:
    """Statistic 5 on paired observations: tracking error, correlation, annualised shortfall, its HAC t, the reading."""
    live, rep = np.asarray(r_live, dtype=float), np.asarray(r_replay, dtype=float)
    d = live - rep
    n = len(d)
    t = _t(d)
    reading = ('insufficient' if n < MIN_OBS else 'behind the replay' if t <= -TRACK_T
               else 'ahead of the replay' if t >= TRACK_T else 'tracks')
    corr = float(np.corrcoef(live, rep)[0, 1]) if n > 1 and live.std() > 0 and rep.std() > 0 else None
    return {'n': n, 'tracking_error': float(d.std(ddof=1) * math.sqrt(ppy)) if n > 1 else None, 'corr': corr,
            'shortfall_ann': float(d.mean() * ppy) if n else None, 'hac_t': t, 'reading': reading}


def statistics(rec: dict, ppy: int, tbill, bench: pd.Series | None, replay: dict | None, pred: dict) -> dict:
    """Statistics 2-6 of the pre-registration on the window's observations. ``tbill``: ``cash(ordinal0, ordinal1)``
    (``drift.accrual``); ``bench``: the declared series' closes, or None for a T-bill benchmark; ``replay``:
    ``{'base': net, 'stress': net}`` daily replay returns, or None."""
    obs = observations(rec['points'])
    r = [o[2] for o in obs]
    rf = [tbill(date.fromisoformat(a).toordinal(), date.fromisoformat(b).toordinal()) for a, b, _ in obs]
    out: dict = {'annualisation': ppy, 'observations': len(obs), 'fill_nav_return': _chain(r)}
    if obs and all(x is not None for x in rf):
        x = [a - b for a, b in zip(r, rf)]
        out['excess_tbills'] = {'total': _chain(r) - _chain(rf), 'sharpe': _ann_ratio(x, ppy), 'hac_t': _t(x)}
    else:
        out['excess_tbills'] = {'reading': 'unavailable: DTB3 does not cover the window'}
    if bench is None:
        out['excess_benchmark'] = {'reading': 'the benchmark is T-bills: statistic 3'}
    else:
        b = [span_close(bench, a, c) for a, c, _ in obs]
        if obs and all(v is not None for v in b):
            act = [x - y for x, y in zip(r, b)]
            var = float(np.var(b, ddof=1)) if len(b) > 1 else 0.0
            out['excess_benchmark'] = {'total_active': _chain(r) - _chain(b), 'information_ratio': _ann_ratio(act, ppy),
                                       'hac_t': _t(act),
                                       'beta': float(np.cov(r, b, ddof=1)[0, 1] / var) if var > 0 else None}
        else:
            out['excess_benchmark'] = {'reading': 'unavailable: the benchmark closes do not cover the window'}
    if replay is not None:
        legs = {}
        for leg, net in replay.items():
            rep = [span_net(net, a, c) for a, c, _ in obs]
            legs[leg] = (tracking(r, rep, ppy) if obs and all(v is not None for v in rep)
                         else {'reading': 'unavailable: the replay does not cover the window'})
        out['tracking'] = {'reading': legs['base'].get('reading'), 'base_cost': legs['base'],
                           'stress_cost': legs.get('stress')}
    navs = [p['nav'] for p in rec['points'] if p['nav'] is not None]
    vol = float(np.std(r, ddof=1) * math.sqrt(ppy)) if len(r) > 1 else None
    if pred.get('source') and pred.get('max_dd'):
        out['drawdown'] = {'worst': drawdown(navs), 'ratio_to_holdout': drawdown(navs) / pred['max_dd'],
                           'vol': vol, 'vol_ratio': vol / pred['vol'] if vol is not None and pred.get('vol') else None,
                           'against': f"{pred['source']} max_dd and vol (the stress-cost leg, as the gate reads it)"}
    else:
        out['drawdown'] = {'worst': drawdown(navs), 'vol': vol, 'reading': 'no prediction'}
    return out


# ---------------------------------------------------------------- one row per sleeve

def row(name: str, rec: dict, through: str, verdicts, pred: dict, pin: dict | None, fills: int | None,
        look: bool = False, comparators: dict | None = None) -> dict:
    """One sleeve's row. Counts, trust and sessions still needed always; figures only at the look, only for a
    trusted sleeve, never for one whose own pre-registration looks later."""
    spec = OWNED.get(name)
    tr = trust(rec, through, verdicts)
    out = {'sleeve': name, 'authority': spec['authority'] if spec else 'gate',
           'benchmark': spec['benchmark'] if spec else forward_benchmark.declaration(name).get('symbol'),
           'window': [rec.get('start'), rec.get('end') or through], 'ended': rec.get('ended'),
           'annualisation': periods_per_year(rec), 'venue': rec['venues'][0] if rec['venues'] else None,
           'config_hash': rec.get('config_hash'), 'fills': fills, 'counts': tr,
           'basis': tr['basis'], 'status': 'trusted' if tr['trusted'] else 'not trusted', 'reasons': tr['reasons'],
           'prediction': pred,
           'sessions_still_needed': sessions_needed(pred, tr['valued_sessions'], periods_per_year(rec))}
    if spec and spec.get('context'):
        out['context'] = spec['context']
    if rec.get('ended'):
        out['reasons'] = [rec['ended']] + out['reasons']
    if not rec.get('start'):
        out['status'], out['basis'] = 'no record', None
        out['reasons'] = [rec['ended']] if rec.get('ended') else ['no fill-NAV valuation in the window yet']
    if not look:
        out['figures'] = WITHHELD
    elif spec and spec.get('own_look'):
        out['figures'] = f"counts only here: its figures wait for its own look ({spec['own_look']})"
    elif not tr['trusted']:
        out['figures'] = 'not trusted: no number'
    else:
        c = comparators or {}
        out['figures'] = statistics(rec, periods_per_year(rec), c['tbill'], c.get('bench'), c.get('replay'), pred)
        out['figures']['basis'] = tr['basis']
    if pin:
        out['pin'] = pin
    return out


# ---------------------------------------------------------------- reading the stores

def records_from_warehouse(path: Path) -> list[dict] | None:
    """The valuation records in the warehouse (``desk.records``), oldest first, the last one per id; None when the
    warehouse or the table is absent."""
    if not Path(path).exists():
        return None
    import duckdb  # requirements-test.txt: on the PC and in CI
    con = duckdb.connect(str(path), read_only=True)
    try:
        rows = con.execute("SELECT body FROM desk.records WHERE stream = 'valuations' ORDER BY id").fetchall()
    except duckdb.Error:
        return None
    finally:
        con.close()
    out: dict[str, dict] = {}
    for (body,) in rows:
        r = json.loads(body)
        if isinstance(r, dict) and r.get('id'):
            out.pop(r['id'], None)
            out[r['id']] = r
    return list(out.values())


def warehouse_built(path: Path) -> dict | None:
    """When the warehouse was built and from which backup (``meta.sources``), or None."""
    if not Path(path).exists():
        return None
    import duckdb
    con = duckdb.connect(str(path), read_only=True)
    try:
        row = con.execute("SELECT backup_key, built_at FROM meta.sources WHERE name = 'desk'").fetchone()
        return {'backup_key': row[0], 'built_at': row[1]} if row else None
    except duckdb.Error:
        return None
    finally:
        con.close()


def fills_from_warehouse(path: Path, name: str, start: str | None, end: str) -> int | None:
    """Fills allocated to the sleeve in its window (``trading.fills_by_strategy``); None when not read."""
    if not start or not Path(path).exists():
        return None
    import duckdb
    con = duckdb.connect(str(path), read_only=True)
    try:
        n = con.execute('SELECT coalesce(sum(fills), 0) FROM trading.fills_by_strategy '
                        'WHERE strategy = ? AND day BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)',
                        [name, start, end]).fetchone()[0]
        return int(n)
    except duckdb.Error:
        return None
    finally:
        con.close()


def read_verdicts(folder: Path | None) -> tuple[dict[str, dict] | None, list[dict]]:
    """Per-day verdicts by day and the sha256 of each file read; (None, []) when no folder was given."""
    if folder is None:
        return None, []
    out, shas = {}, []
    for p in sorted(Path(folder).glob('????-??-??.json')):
        raw = p.read_bytes()
        shas.append({'file': p.name, 'sha256': hashlib.sha256(raw).hexdigest()})
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict) and _day(d.get('day')):
            out[d['day']] = d
    return out, shas


def _commit() -> str | None:
    try:
        return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=REPO, capture_output=True, text=True,
                              check=True).stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def pins(previous: dict, now: str, passing: list) -> dict:
    """Each gate sleeve's configuration, recorded once at its first interim read and kept after (statistic 5).
    ``passing``: ``live.passing()``."""
    out = dict(previous)
    commit = None
    for exp in passing:
        if exp.name in out or exp.name in OWNED:
            continue
        commit = commit or _commit()
        state = registry.load_state(exp.name)
        out[exp.name] = {'selected': state.get('selected'), 'hash': fill_nav.config_version(exp)['hash'],
                         'tier': exp.tier, 'verdict': state.get('verdict'), 'commit': commit, 'recorded_at': now}
    return out


def replay(name: str, pin: dict) -> dict:
    """The backtest engine on the pinned rule and configuration, full price history to each date, base and stress
    cost. ``registry.simulate`` directly: no holdout, no trial row, no results file."""
    exp = registry.Experiment.load(name)
    cfg = {**exp.fixed, **(pin.get('selected') or {})}
    prices = exp.prices(refresh=True)
    return {'base': registry.simulate(exp, prices, cfg, exp.cost_bps).net,
            'stress': registry.simulate(exp, prices, cfg, exp.stress_cost_bps).net}


# ---------------------------------------------------------------- the run

def scorecard(records: list[dict] | None, verdicts, result, pinned: dict, fills, today: str, current: set | None = None,
              look: bool = False, comparators=None, pauses: dict | None = None) -> dict:
    """Every row. ``result(name)``: the results file or None; ``fills(name, start, end)``: the fill count or None;
    ``current``: the gate sleeves ``live.passing()`` returns now (a pinned one missing has left); ``comparators(name,
    rec)``: the look's comparators; ``pauses``: ``live.SLEEVE_PAUSES``."""
    start = first_session()
    through = min(END, (date.fromisoformat(today) - timedelta(days=1)).isoformat())
    names = set(pinned) | set(OWNED)
    if records:
        names |= {r.get('sleeve') for r in records if isinstance(r, dict) and r.get('sleeve')
                  and _day(r.get('date')) and start <= _day(r.get('date')) <= END}
    rows = []
    for name in sorted(n for n in names if n not in EXCLUDED):
        pin = pinned.get(name)
        rec = sleeve_record(records or [], name, start, through, pin, (pauses or {}).get(name))
        if current is not None and pin and name not in current and rec['points'] and not rec['ended']:
            rec['ended'], rec['end'] = LEFT, rec['points'][-1]['date']
        pred = prediction(None if name in OWNED else result(name), name)
        r = row(name, rec, through, verdicts, pred, pin, fills(name, rec.get('start'), rec.get('end') or through),
                look, comparators(name, rec) if look and comparators else None)
        if records is None:
            r['status'], r['reasons'] = 'blocked', ['no valuation series read (#2816; build the warehouse with --pull)']
        rows.append(r)
    return {'study': STUDY, 'preregistration': PREREG, 'mode': 'look' if look else 'interim', 'as_of': today,
            'window': [start, END], 'through': through, 'look_on': LOOK_ON, 'rows': rows}


def look_gaps(res: dict) -> list[str]:
    """Every comparator a look's figures could not compute (a stale cache, DTB3 not out yet): the one look must not
    be spent on them, so ``main`` writes nothing while any is listed."""
    out = []
    for r in res['rows']:
        f = r.get('figures')
        if not isinstance(f, dict):
            continue
        legs = {'excess_tbills': f.get('excess_tbills'), 'excess_benchmark': f.get('excess_benchmark'),
                **{f'tracking {k}': v for k, v in (f.get('tracking') or {}).items() if isinstance(v, dict)}}
        out += [f"{r['sleeve']} {k}" for k, v in legs.items()
                if isinstance(v, dict) and str(v.get('reading', '')).startswith('unavailable')]
    return out


def _f(v, fmt='{:.3f}'):
    return '-' if v is None else fmt.format(v) if isinstance(v, (int, float)) else str(v)


def write_markdown(res: dict, path: Path) -> None:
    lines = [f"# Forward scorecard per sleeve ({res['mode']} read, {res['as_of']})", '',
             f"Pre-registration: `{res['preregistration']}` (#2821). Window {res['window'][0]}..{res['window'][1]}, "
             f"read through {res['through']}; the one look on or after {res['look_on']}. "
             + ('Counts only: no return, excess, tracking figure, drawdown or t before the look.' if res['mode'] == 'interim'
                else 'Figures only for trusted sleeves; each names its basis.'), '',
             '| sleeve | authority | benchmark | status | basis | sessions / valued / obs | clean recon | fills '
             '| still needed at 100% / 50% | pinned config |', '|---|---|---|---|---|---|---|---|---|---|']
    for r in res['rows']:
        c, need = r['counts'], r['sessions_still_needed']
        need_txt = (f"{need['at_100pct']} / {need['at_50pct']}" if 'at_100pct' in need else need['reading'])
        pin = r.get('pin') or {}
        lines.append(f"| {r['sleeve']} | {r['authority']} | {r['benchmark'] or '-'} | {r['status']} | {r['basis'] or '-'} | "
                     f"{c['window_sessions']} / {c['valued_sessions']} / {c['observations']} | "
                     f"{_f(c['clean_sessions'], '{}')} of {c['nyse_sessions']} | {_f(r['fills'], '{}')} | {need_txt} | "
                     f"{(pin.get('hash') or '-')}{' @ ' + pin['commit'][:8] if pin.get('commit') else ''} |")
    lines += ['', 'Reasons:']
    lines += [f"- {r['sleeve']}: {'; '.join(r['reasons']) or 'none'}" for r in res['rows']]
    lines += ['', f'Sessions still needed: Bailey & Lopez de Prado (2012) minimum track record length at 95% from each '
              f'holdout\'s stored stressed per-period Sharpe, {FAT_TAILS}; minus valued sessions so far.', '',
              'Measurement only: no figure here is a bar for a verdict, a cap or a kill.']
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}')
    ap.add_argument('--look', action='store_true', help=f'the one look, on or after {LOOK_ON}')
    ap.add_argument('--warehouse', type=Path, default=WAREHOUSE)
    ap.add_argument('--live', type=Path, default=None, help='a directory holding valuations.jsonl, instead of the warehouse')
    ap.add_argument('--reconciliation', type=Path, default=None, help='<LAB_LIVE_DIR>/reconciliation, pulled')
    args = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    review = registry.holdout_review(STUDY) if args.look else None
    if args.look and today < LOOK_ON:
        raise SystemExit(f'refused: the look is on or after {LOOK_ON}')
    target = RESULTS / FILE
    previous = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    if previous.get('mode') == 'look':
        raise SystemExit('refused: the look was taken once already')
    from lab.trading import live  # import only: lab/trading is read-only here
    records = fill_nav.read(args.live) if args.live is not None else records_from_warehouse(args.warehouse)
    verdicts, shas = read_verdicts(args.reconciliation)
    passing = live.passing()
    pinned = pins(previous.get('pins') or {}, now.isoformat(timespec='seconds'), passing)

    def result(name):
        p = RESULTS / f'{name}.json'
        return json.loads(p.read_text(encoding='utf-8')) if p.exists() else None

    def fills(name, start, end):
        return fills_from_warehouse(args.warehouse, name, start, end) if args.live is None else None

    def comparators(name, rec):
        from lab.research import drift
        spec = OWNED.get(name)
        symbol = spec['benchmark'] if spec else forward_benchmark.declaration(name).get('symbol')
        bench = None if symbol in (None, TBILLS) else data.bars(symbol, refresh=True)['close']
        return {'tbill': drift.accrual(drift.tbill(today)), 'bench': bench,
                'replay': replay(name, pinned[name]) if name in pinned and rec['points'] else None}

    res = scorecard(records, verdicts, result, pinned, fills, today, {e.name for e in passing}, args.look, comparators,
                    live.SLEEVE_PAUSES)
    gaps = look_gaps(res)
    if gaps:
        raise SystemExit(f"refused, nothing written: the look's comparators do not cover the window: {', '.join(gaps)}")
    res['pins'] = pinned
    if review:
        res['review'] = review
    res['sources'] = {'valuations': ('live dir' if args.live is not None else
                                     'warehouse desk.records' if records is not None else None),
                      'warehouse': warehouse_built(args.warehouse) if args.live is None else None,
                      'reconciliation_files': shas, 'data_version': data.DATA_VERSION}
    target.write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(f"{STUDY}: {res['mode']} read {today}, {len(res['rows'])} sleeves -> {target}")


if __name__ == '__main__':
    main()

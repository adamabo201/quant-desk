"""Backtest drift: a daily check of each live sleeve's fill record against what its backtest expected, above T-bills.

The question behind ADR 0025's April 2027 drop clause, asked every day instead of once: is a sleeve doing worse than
its backtest by more than chance? For each sleeve the trader runs (``alphas.sleeve_specs``: PASS and INCUBATE):

* **Live.** Its fill-attributed net NAV (``lab.accounting.fill_nav``, after fees) from inception to its latest reconciled
  valuation, minus what 3-month T-bills paid over the same days (``excess``).
* **Expected.** Every window of the same number of calendar days in its holdout curve (``leaderboard.json``
  ``equity``, net of the backtest's costs), each minus what T-bills paid over its own dates
  (``alphas.pace_range`` with ``cash``): the range the backtest gave a record this long.
* **Verdict.** The live excess's percentile among those windows: under the 5th is ``below`` and the sleeve is
  **flagged**; under the 20th is ``watch``; else ``in_range``. ``too_early`` under ``alphas.RANGE_MIN_DAYS`` days or
  ``RANGE_MIN_WINDOWS`` windows; ``unavailable`` (with ``reason``) without a reconciled fill record, a holdout curve
  or T-bill rates covering the dates. Never a guessed number.

T-bills: FRED's DTB3 (the 3-month bill's secondary-market rate, the series ^IRX tracks), simple interest per calendar
day, the last rate carried at most ``cash_hurdle.EDGE_DAYS`` past the series' end.

``refresh`` (terminal/scheduler.py's ``drift`` job, hourly; T-bills are read at most once a UTC day) appends one record
per sleeve and UTC day to ``<LAB_LIVE_DIR>/drift.jsonl`` (append only; a new valuation the same day adds a line and
readers keep the last per day). ``view`` serves ``alphas[].drift`` in /api/desk: the latest check, ``flag`` and the
first day of the current run of ``below`` days (``since``). Each record also carries ``stats``
(``lab.research.drift_stats``: CUSUM, Kolmogorov-Smirnov, mean and hit-rate z, volatility and drawdown ratios on the session
returns), which can say ``drift`` long before the percentile does. A monitor, not a gate: nothing reads it to trade, size
or kill, and it is not on ops/review_gates.py MONEY_PATHS.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path

from lab.research import cash_hurdle, drift_stats
from lab.desk import alphas, book
from lab.paths import REPO as ROOT

FILE = 'drift.jsonl'
SERIES = 'DTB3'
BASIS = ('fill NAV after fees, minus 3-month T-bills over the same days, against every same-length holdout window '
         'minus its own T-bills; monitor only')
SCHEMA = 1
DAY_COUNT = 365  # simple interest per calendar day: the desk's one T-bill day count (alphas[].vs_tbills)
TBILL_SOURCE = f'FRED {SERIES} (3-month T-bill, secondary market)'  # the gate's ^IRX stays lab.research.cash_hurdle (ADR 0027)
TBILL_BASIS = (f'simple interest, actual/{DAY_COUNT}, each calendar day at the latest {SERIES} rate, '
               'from the fill record\'s first day to its latest valuation')
LIVE_TIERS = ('promoted', 'incubation')
_RF: dict = {}
_LOCK = threading.Lock()


def live_dir(state_dir=None) -> Path:
    return Path(state_dir or os.environ.get('LAB_LIVE_DIR') or ROOT / 'data' / 'live')  # lab.trading.live.STATE_DIR


def path(state_dir=None) -> Path:
    return live_dir(state_dir) / FILE


def tbill(today: str, fetch=None) -> list[tuple[str, float]]:
    """DTB3 as [(ISO date, decimal rate)], read from FRED at most once per UTC day."""
    with _LOCK:
        if _RF.get('day') == today:
            return _RF['rows']
    from lab.macro import fuel
    rows = [(d, v / 100) for d, v in fuel.parse((fetch or fuel._get)(SERIES, '2000-01-01'))]
    with _LOCK:
        _RF.update(day=today, rows=rows)
    return rows


def cached() -> list[tuple[str, float]]:
    """The DTB3 rows the drift job last read (``tbill``), [] before its first read; never a fetch (a request path)."""
    with _LOCK:
        return list(_RF.get('rows') or [])


def accrual(rows: list[tuple[str, float]]):
    """``cash(start, end)``: T-bills' simple interest between two ordinal days, or None outside the series."""
    if not rows:
        return lambda a, b: None
    first, last = date.fromisoformat(rows[0][0]).toordinal(), date.fromisoformat(rows[-1][0]).toordinal()
    end = last + cash_hurdle.EDGE_DAYS
    at = {date.fromisoformat(d).toordinal(): r for d, r in rows}
    acc, rate, total = [0.0], rows[0][1], 0.0
    for day in range(first, end):
        rate = at.get(day, rate)
        total += rate / DAY_COUNT
        acc.append(total)  # acc[k]: interest from ``first`` to ``first + k``
    return lambda a, b: acc[b - first] - acc[a - first] if first <= a <= b <= end else None


def book_day(at) -> int | None:
    """An ISO time or date as an ordinal day, or None."""
    try:
        return date.fromisoformat(str(at)[:10]).toordinal()
    except ValueError:
        return None


def stats(series, curve) -> dict:
    """``lab.research.drift_stats.compare`` of the fill record's session returns against the holdout curve's, cut to what a
    daily record keeps: the verdict, the flags and each test's headline number. Never raises."""
    try:
        live_days = [book_day(x[0]) for x in series or () if isinstance(x, (list, tuple)) and x and book_day(x[0])]
        curve_days = [x[0] if isinstance(x[0], int) else book_day(x[0]) for x in curve or ()
                      if isinstance(x, (list, tuple)) and x]
        c = drift_stats.compare(drift_stats.returns_from_cumulative(series), drift_stats.returns_from_curve(curve),
                                spacing=drift_stats.spacing_of(live_days, [d for d in curve_days if d]))
    except Exception as e:  # noqa: BLE001 - a monitor's extra test never stops the record
        return {'verdict': 'unavailable', 'reason': f'{type(e).__name__}: {e}'[:160]}
    t = c['tests']
    return {'verdict': c['verdict'], 'flags': c['flags'], 'n': c['n'], 'reason': c.get('reason'),
            'spacing': c.get('spacing'), 'basis': c.get('basis'),
            'cusum': (t.get('cusum') or {}).get('stat'), 'ks_p': (t.get('ks') or {}).get('p'),
            'mean_z': (t.get('mean_z') or {}).get('z'), 'hit_rate_z': (t.get('hit_rate') or {}).get('z'),
            'vol_ratio': (t.get('volatility') or {}).get('ratio'), 'dd_ratio': (t.get('drawdown') or {}).get('ratio')}


def check(name: str, row: dict | None, valuation: dict | None, cash, today: str) -> dict:
    """One sleeve's record for ``today``."""
    out = {'schema': SCHEMA, 'date': today, 'sleeve': name, 'verdict': 'unavailable', 'reason': None, 'pnl_at': None,
           'sessions': None, 'days': None, 'fill_return': None, 'cash_return': None, 'excess': None,
           'percentile': None, 'p5': None, 'p50': None, 'windows': None}
    f = alphas.fill_forward(valuation)
    start = book._when(f.get('since') or next((at for at, _ in f.get('series') or []), None))
    end = book._when(f.get('pnl_at'))
    curve = (row or {}).get('holdout_curve')
    if f.get('status') != 'reconciled' or start is None or end is None or f.get('pnl') is None:
        return {**out, 'reason': f"no reconciled fill record ({f.get('reason') or f.get('status')})"}
    out.update(pnl_at=f['pnl_at'], sessions=f.get('available_n'), fill_return=f['pnl'])
    if not curve:
        return {**out, 'reason': 'no holdout curve in lab/results/leaderboard.json'}
    out['stats'] = stats(f.get('series'), curve)
    bill = cash(start.toordinal(), end.toordinal())
    if bill is None:
        return {**out, 'reason': f'T-bill rates ({SERIES}) do not cover {start.date()}..{end.date()}'}
    excess = f['pnl'] - bill
    r = alphas.pace_range(curve, excess, (end - start).total_seconds() / 86400, cash=cash)
    out.update(cash_return=round(bill, 6), excess=round(excess, 6), days=r['days'], windows=r['windows'],
               percentile=r['percentile'], p5=r['p5'], p50=r['p50'], verdict=r['verdict'])
    return out


def read(state_dir=None) -> list[dict]:
    """The log's records, oldest first (desk.sqlite overlaid with drift.jsonl);
    a line a crash cut short is skipped, deduplicating identical lines."""
    if isinstance(state_dir, Path) and (state_dir.is_file() or state_dir.name.endswith('.jsonl')):
        state = state_dir.parent
        file_path = state_dir
    else:
        state = live_dir(state_dir)
        file_path = path(state_dir)

    db_path = state / 'desk.sqlite'
    out: list[dict] = []
    seen: set[str] = set()

    if db_path.exists():
        try:
            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                cur = con.execute("SELECT body FROM records WHERE stream = 'drift' ORDER BY id ASC")
                for (body,) in cur:
                    stripped = body.strip()
                    if not stripped or stripped in seen:
                        continue
                    seen.add(stripped)
                    try:
                        r = json.loads(body)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and r.get('sleeve') and r.get('date'):
                        out.append(r)
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            pass

    if file_path.exists():
        try:
            for line in file_path.read_text(encoding='utf-8').splitlines():
                stripped = line.strip()
                if not stripped or stripped in seen:
                    continue
                seen.add(stripped)
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get('sleeve') and r.get('date'):
                    out.append(r)
        except (OSError, UnicodeDecodeError):
            pass

    return out


def latest(state_dir=None) -> dict:
    """Latest drift record per sleeve (alias for view(read(state_dir)))."""
    return view(read(state_dir))


def refresh(state_dir=None, now: datetime | None = None, *, fetch=None, rows=None, specs=None, valuations=None) -> dict:
    """The daily check: append today's record of each live sleeve whose latest valuation is new, and return ``view``."""
    from lab.accounting import fill_nav
    now = now or datetime.now(timezone.utc)
    today = now.date().isoformat()
    state = live_dir(state_dir)
    specs = alphas.sleeve_specs() if specs is None else specs
    rows = alphas.leaderboard_rows() if rows is None else rows
    valuations = fill_nav.history(fill_nav.read(state)) if valuations is None else valuations
    try:
        cash, rf_error = accrual(tbill(today, fetch)), None
    except Exception as e:  # noqa: BLE001 - recorded as unavailable, never a guessed rate
        cash, rf_error = (lambda a, b: None), f'{type(e).__name__}: {e}'[:160]
    by_name = {r.get('experiment'): r for r in rows}
    existing = read(state)
    seen = {(r['date'], r['sleeve']): r.get('pnl_at') for r in existing}
    new = []
    for name, spec in sorted(specs.items()):
        if (spec or {}).get('tier') not in LIVE_TIERS:
            continue
        rec = check(name, by_name.get(name), valuations.get(name), cash, today)
        if rf_error and rec['verdict'] == 'unavailable' and rec['reason'].startswith('T-bill'):
            rec['reason'] = f'T-bill rates ({SERIES}) unreadable: {rf_error}'
        if (today, name) in seen and seen[(today, name)] == rec['pnl_at']:
            continue
        new.append({**rec, 'at': now.isoformat(timespec='seconds')})
    if new:
        p = path(state)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open('a', encoding='utf-8', newline='\n') as fh:
            for r in new:
                fh.write(json.dumps(r, sort_keys=True) + '\n')
            fh.flush()
            os.fsync(fh.fileno())
    return {'appended': len(new), 'sleeves': view(existing + new)}


def view(records: list[dict]) -> dict:
    """``alphas[].drift`` per sleeve: the latest check, ``flag`` (verdict ``below``), ``since`` (the first day of the
    current run of ``below`` days; an ``unavailable`` day neither breaks nor extends it) and ``basis``."""
    days: dict[str, dict[str, dict]] = {}
    for r in records:
        days.setdefault(r['sleeve'], {})[r['date']] = r  # the last record of a day wins
    out = {}
    for name, by_day in days.items():
        ordered = [by_day[d] for d in sorted(by_day)]
        latest = next((r for r in reversed(ordered) if r.get('verdict') != 'unavailable'), ordered[-1])
        since = None
        for r in reversed(ordered):
            if r.get('verdict') == 'unavailable':
                continue
            if r.get('verdict') != 'below':
                break
            since = r['date']
        flag = latest.get('verdict') == 'below'
        out[name] = {**{k: v for k, v in latest.items() if k not in ('schema', 'at')}, 'checked': ordered[-1]['date'],
                     'flag': flag, 'since': since if flag else None, 'basis': BASIS}
    return out


_SERVED: dict = {}


def served(state_dir=None) -> dict:
    """``view`` of the log for /api/desk, re-read only when the file or database changes."""
    if isinstance(state_dir, Path) and (state_dir.is_file() or state_dir.name.endswith('.jsonl')):
        state = state_dir.parent
        p = state_dir
    else:
        state = live_dir(state_dir)
        p = path(state_dir)

    db_p = state / 'desk.sqlite'
    mtime, size = 0, 0
    try:
        st = p.stat()
        mtime, size = st.st_mtime_ns, st.st_size
    except OSError:
        pass

    db_mtime, db_size = 0, 0
    try:
        db_st = db_p.stat()
        db_mtime, db_size = db_st.st_mtime_ns, db_st.st_size
    except OSError:
        pass

    if mtime == 0 and db_mtime == 0:
        return {}
    key = (str(p), mtime, size, db_mtime, db_size)
    if _SERVED.get('key') != key:
        _SERVED.update(key=key, value=view(read(state_dir)))
    return _SERVED['value']

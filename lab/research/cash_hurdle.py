"""Cash hurdle, report-only: each leaderboard row's holdout return over the 13-week T-bill for the same dates.

The gate never asked whether a strategy beats cash (docs/research/2026-10-14-strategy-book.md, proposal 3). This
answers it beside the gate: nothing here is read by ``registry.verdict``, ``lab.trading.live`` or any allocation, and no
results file other than ``results/cash_hurdle.json`` is written. ``python -m lab board`` and ``reassess`` write it;
the service merges it into /api/research rows (``annotate``).

Return: the holdout CAGR (backtest rows from the leaderboard, study rows from their study's ``holdout.selected``).
Cash: the mean Yahoo ^IRX yield over the same window (the series ``lab.research.studies.xvenue_common.cash_rate`` uses),
cached under data/cache by ``lab.data.loaders.bars``; point-in-time does not matter for a cash rate. The excess is
CAGR minus that mean yield, an approximation good to about 0.1%/yr at a 4% rate. A row the inputs do not cover is
null with a reason, never a guessed number.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd

from lab.paths import RESULTS

FILE = 'cash_hurdle.json'
SYMBOL = '^IRX'
EDGE_DAYS = 10  # the series must start and end within this many days of the window's ends
FIELDS = ('holdout_ann_return', 'cash_rate', 'holdout_excess_cash', 'cash_reason')
BASIS = ('holdout CAGR minus the mean 13-week T-bill yield (Yahoo ^IRX) over the same dates; report-only, '
         'not part of the verdict')


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def tbill() -> pd.Series:
    """The 13-week T-bill yield as a decimal, by date."""
    from lab.data import loaders as data
    return data.bars(SYMBOL)['close'].dropna() / 100


def cash_rate(series: pd.Series, start: str, end: str) -> tuple[float | None, str | None]:
    """(mean yield over [start, end], reason when the series does not cover the window)."""
    s = series.loc[start:end]
    if s.empty:
        return None, f'T-bill series has no data in {start}..{end}'
    slack = pd.Timedelta(days=EDGE_DAYS)
    if s.index[0] > pd.Timestamp(start) + slack or s.index[-1] < pd.Timestamp(end) - slack:
        return None, (f'T-bill series covers {s.index[0].date()}..{s.index[-1].date()}, '
                      f'not the window {start}..{end}')
    return round(float(s.mean()), 4), None


def holdout_return(row: dict, results: Path = RESULTS) -> tuple[float | None, str | None, str | None, str | None]:
    """(annualized holdout return, window start, window end, reason when there is none) of one leaderboard row."""
    if row.get('verdict') in ('ERROR', 'NOT_RUN'):
        return None, None, None, f"no holdout ({row.get('verdict')})"
    if row.get('study'):
        try:
            res = json.loads((results / f"{row['study']}.json").read_text())
        except (OSError, ValueError):
            return None, None, None, f"study results file {row['study']}.json unreadable"
        sel = (res.get('holdout') or {}).get('selected') or {}
        ret, start, end = sel.get('cagr'), sel.get('start'), sel.get('end')
    else:
        ret, start, end = row.get('holdout_cagr'), row.get('holdout_start'), row.get('holdout_end')
    if not _finite(ret):
        return None, start, end, 'no holdout CAGR saved'
    if not (isinstance(start, str) and isinstance(end, str)):
        return None, start, end, 'no holdout window saved'
    return float(ret), start, end, None


def row_hurdle(row: dict, series: pd.Series | None, series_error: str | None = None,
               results: Path = RESULTS) -> dict:
    ret, start, end, reason = holdout_return(row, results)
    out = {'holdout_ann_return': None if ret is None else round(ret, 6), 'cash_rate': None,
           'holdout_excess_cash': None, 'cash_window': [start, end] if start and end else None, 'cash_reason': reason}
    if out['cash_window']:  # the cash rate is shown even when the holdout return is missing
        if series is None:
            why = f'T-bill series unavailable: {series_error}'
        else:
            out['cash_rate'], why = cash_rate(series, start, end)
        out['cash_reason'] = reason or why
    if ret is not None and out['cash_rate'] is not None:
        out['holdout_excess_cash'] = round(ret - out['cash_rate'], 4)
    return out


def build(board: dict, series: pd.Series | None, series_error: str | None = None, results: Path = RESULTS) -> dict:
    """The file's content. No timestamp: a re-run on the same inputs writes the same bytes."""
    rows = {e['experiment']: row_hurdle(e, series, series_error, results)
            for e in board.get('experiments') or [] if isinstance(e, dict) and e.get('experiment')}
    return {'basis': BASIS, 'source': f'{SYMBOL} via lab.data.bars', 'experiments': rows}


def write(results: Path = RESULTS) -> dict:
    board = json.loads((results / 'leaderboard.json').read_text())
    try:
        series, err = tbill(), None
    except Exception as e:  # noqa: BLE001 - reported per row, never a guessed rate
        series, err = None, f'{type(e).__name__}: {e}'[:160]
    out = build(board, series, err, results)
    (results / FILE).write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    return out


def annotate(board: dict, hurdle: dict | None) -> dict:
    """The leaderboard with ``FIELDS`` on every row. A row the file does not hold, or whose holdout changed since the
    file was written, is null with the reason."""
    if not isinstance(board, dict):
        return board
    saved = (hurdle or {}).get('experiments') or {} if isinstance(hurdle, dict) else {}
    out = []
    for e in board.get('experiments') or []:
        if not isinstance(e, dict):
            out.append(e)
            continue
        h = saved.get(e.get('experiment'))
        if not isinstance(h, dict):
            h = {'cash_reason': f'not computed: python -m lab board writes lab/results/{FILE}'}
        elif not e.get('study') and h.get('holdout_ann_return') is not None and (
                h.get('cash_window') != [e.get('holdout_start'), e.get('holdout_end')]
                or not _finite(e.get('holdout_cagr'))
                or abs(h['holdout_ann_return'] - e['holdout_cagr']) > 1e-6):
            h = {'cash_reason': f'stale: the holdout changed since lab/results/{FILE} was written'}
        out.append({**e, **{k: h.get(k) for k in FIELDS}})
    return {**board, 'experiments': out}

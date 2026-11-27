"""Look-ahead and warm-up checks of a signal function before its holdout (#3264).

Modelled on freqtrade's ``lookahead-analysis`` and ``recursive-analysis``
(https://www.freqtrade.io/en/stable/lookahead-analysis/). A signal maps a price panel (``{field: frame}``) to
target weights (a frame, or ``backtest.Legs``) decided with data up to the close of each row (``backtest``).

* Truncation: for each of ``TRUNCATION_DATES`` decision dates spread evenly over the window, the signal is re-run
  on the panel cut after that date. Its row on that date must equal the full run's (``EXACT_ATOL``): a row that
  moves when later bars are removed read them (a centred rolling mean, ``shift(-1)``, a full-sample normalisation).
  A ``Legs`` signal is cut per leg (``LEG_CUTS``): the overnight leg of t is held from the close of t-1, so it is
  compared on the panel cut after t-1 (the row of t kept, all blank); the intraday leg and a roll, held from the open
  of t, on the cut that keeps only that open; a stop fill (``exit_price``) reads its own bar's range, so it is compared
  on the cut after the close of t (the high or low of t passes, a bar of t+1 fails). An occasional leak (on event
  days only) can fall between the sampled dates.
* Warm-up: the signal is re-run from two later starts, ``warmup_bars`` and (where the panel allows) twice that
  before the compared rows. On every row of the window at least ``warmup_bars`` after the latest start, both runs
  must agree with the full run within
  ``WARMUP_ATOL`` (0.1% of equity, so an exponential average's tail is no failure): a difference means the signal
  depends on where the data begins (an expanding statistic, an unconverged recursion, or a calendar counted from
  the first row under a name other than ``rebalance``), not necessarily a leak. The rows dropped are a multiple of
  the configuration's whole-number ``*rebalance*`` periods, so a rebalance calendar counted from the first row keeps
  its phase; only whole-number parameters lengthen the warm-up (a float half-life does not).

It compares signals only, never returns, so it is not a look at a holdout. Out of scope: inputs fixed before the
cut (a FRED or Yahoo series a strategy loads itself, and the perps ``funding_signal``, computed once on the
development panel and only reindexed), and, for a weights frame, a leak inside the decision bar (for a
close-executed signal that is the 15-minute-early study, ``lab/research/studies/ibs_timing.py``).

``status``: ``fail`` when a check found a difference at any cut (``registry.holdout`` refuses the holdout), even if
other cuts raised; ``unchecked`` when none differed but one could not run (the signal raised on a cut, named in
``errored``, or the panel is too short; recorded on the holdout, not blocking), else ``pass``.
"""
from __future__ import annotations

import math
from typing import Callable

import numpy as np
import pandas as pd

from lab.research.backtest import Legs

TRUNCATION_DATES = 8
WARMUP_BARS = 504  # two years of sessions: a 252-day lookback plus its own warm-up
EXACT_ATOL = 1e-9
WARMUP_ATOL = 1e-3
SHOWN = 5  # mismatching dates kept in the record
# What a Legs frame of day t may read: nothing of t (overnight, held from the close of t-1), the open of t (intraday
# and a roll, held from that open), or the whole bar of t (a stop fill, inside that bar's range).
LEG_CUTS = {'overnight': 'prior close', 'intraday': 'open', 'roll': 'open', 'exit_price': 'close'}

Signal = Callable[[dict], 'pd.DataFrame | Legs']


def _frames(target) -> dict[str, pd.DataFrame]:
    if isinstance(target, Legs):
        return {key: value for key, value in (('overnight', target.overnight), ('intraday', target.intraday),
                                              ('exit_price', target.exit_price), ('roll', target.roll))
                if value is not None}
    return {'target': target}


def _gaps(a, b, rows: pd.Index, keys: set[str] | None = None) -> tuple[float, list[str]]:
    """The largest absolute difference between two targets on ``rows`` (a missing row or symbol is NaN, two NaNs
    agree, a NaN against a number is an infinite gap) and the dates where it is not zero, compared per frame (only
    those in ``keys`` when given)."""
    fa, fb = ({k: v for k, v in _frames(t).items() if keys is None or k in keys} for t in (a, b))
    worst, dates = 0.0, set()
    for key in sorted(set(fa) | set(fb)):
        if key not in fa or key not in fb:
            return math.inf, [str(rows[0].date())] if len(rows) else []
        cols = fa[key].columns.union(fb[key].columns)
        x = fa[key].reindex(index=rows, columns=cols).to_numpy(dtype=float)
        y = fb[key].reindex(index=rows, columns=cols).to_numpy(dtype=float)
        gap = np.where(np.isnan(x) & np.isnan(y), 0.0, np.abs(x - y))
        gap = np.where(np.isnan(gap), np.inf, gap)
        if gap.size:
            worst = max(worst, float(gap.max()))
            dates |= {str(rows[i].date()) for i in np.flatnonzero(gap.max(axis=1) > 0)}
    return worst, sorted(dates)


def _num(gap: float) -> float | str:
    """A gap as stored in JSON: a number, or 'missing' where one run has a value the other has not."""
    return gap if math.isfinite(gap) else 'missing'


def _blank_last(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    out.iloc[-1] = np.nan
    return out


def _leg_cut(cut: dict, known: str) -> dict:
    """A panel cut after day t with only what a leg of t may know: nothing of t, its open, or its whole bar."""
    if known == 'close':
        return cut
    return {key: frame if known == 'open' and key == 'open' else _blank_last(frame) for key, frame in cut.items()}


def _cut(prices: dict, start: int = 0, end: pd.Timestamp | None = None) -> dict:
    return {key: (frame.iloc[start:] if end is None else frame.iloc[start:].loc[:end]) for key, frame in prices.items()}


def _errored(cut: str, error: Exception) -> dict:
    return {'cut': cut, 'error': f'{type(error).__name__}: {error}'[:300]}


def _outcome(record: dict, bad, errored: list[dict], cuts: int) -> dict:
    """``record`` with its ``status``: ``fail`` on any mismatch, even when other cuts raised; else ``unchecked`` when a
    cut raised (``errored`` names the first ``SHOWN``, ``reason`` how many); else ``pass``."""
    status = 'fail' if bad else 'unchecked' if errored else 'pass'
    out = {'status': status, **record}
    if errored:
        out['errored'], out['errored_count'] = errored[:SHOWN], len(errored)
    if status == 'unchecked':
        out['reason'] = f"{len(errored)} of {cuts} cut(s) could not run, first {errored[0]['cut']}: {errored[0]['error']}"
    return out


def truncation(signal: Signal, prices: dict, window: tuple[str, str], full=None,
               dates: int = TRUNCATION_DATES, atol: float = EXACT_ATOL) -> dict:
    """Re-run ``signal`` with the bars after each of ``dates`` decision dates in ``window`` removed."""
    index = prices['close'].index
    rows = index[(index >= pd.Timestamp(window[0])) & (index <= pd.Timestamp(window[1]))]
    if len(rows) < 2:
        return {'status': 'unchecked', 'reason': 'window has fewer than two sessions'}
    full = signal(prices) if full is None else full
    picks = rows[sorted(set(np.linspace(0, len(rows) - 2, min(dates, len(rows) - 1)).round().astype(int)))]
    legs = isinstance(full, Legs)
    worst, bad, errored = 0.0, [], []
    groups = ({known: {k for k, v in LEG_CUTS.items() if v == known} for known in dict.fromkeys(LEG_CUTS.values())}
              if legs else {'close': None})
    for day in picks:
        cut = _cut(prices, end=day)
        try:
            gap = max(_gaps(signal(_leg_cut(cut, known)), full, pd.DatetimeIndex([day]), keys)[0]
                      for known, keys in groups.items())
        except Exception as error:  # this cut is unchecked; a mismatch at another cut still fails
            errored.append(_errored(str(day.date()), error))
            continue
        worst = max(worst, gap)
        if gap > atol:
            bad.append(str(day.date()))
    return _outcome({'dates': [str(d.date()) for d in picks], 'max_gap': _num(worst), 'atol': atol,
                     'mismatched': bad[:SHOWN], 'mismatched_count': len(bad),
                     'cut': dict(LEG_CUTS) if legs else 'close of the date'}, bad, errored, len(picks))


def warmup(signal: Signal, prices: dict, window: tuple[str, str], full=None, bars: int = WARMUP_BARS,
           phase: int = 1, atol: float = WARMUP_ATOL) -> dict:
    """Re-run ``signal`` from two later starts, ``bars`` and (if the panel has them) ``2 * bars`` rows before the
    compared rows, each a multiple of ``phase`` rows into the panel."""
    index = prices['close'].index
    first = max(int(index.searchsorted(pd.Timestamp(window[0]))), bars + phase)
    last = int(index.searchsorted(pd.Timestamp(window[1]), side='right'))
    starts = [s for s in (((first - bars) // phase) * phase, ((first - 2 * bars) // phase) * phase) if s > 0]
    if first >= last or not starts:
        return {'status': 'unchecked', 'reason': f'panel too short for a {bars}-bar warm-up inside the window'}
    rows = index[first:last]
    full = signal(prices) if full is None else full
    runs, worst, bad, errored = {}, 0.0, set(), []
    for start in dict.fromkeys(starts):
        try:
            gap, dates = _gaps(signal(_cut(prices, start)), full, rows)
        except Exception as error:  # this start is unchecked; a mismatch from another start still fails
            errored.append(_errored(str(index[start].date()), error))
            continue
        runs[str(index[start].date())] = _num(gap)
        worst = max(worst, gap)
        if gap > atol:
            bad |= set(dates)
    bad = sorted(bad)
    return _outcome({'starts': runs, 'compared_from': str(rows[0].date()), 'bars': bars, 'phase': phase,
                     'max_gap': _num(worst), 'atol': atol, 'mismatched': bad[:SHOWN], 'mismatched_count': len(bad)},
                    bad, errored, len(dict.fromkeys(starts)))


def warmup_bars(config: dict) -> int:
    """``WARMUP_BARS``, or twice the largest whole-number parameter of the configuration if that is longer (a
    600-day lookback gets 1,200 bars)."""
    ints = [v for v in config.values() if isinstance(v, int) and not isinstance(v, bool)]
    return max([WARMUP_BARS] + [2 * v for v in ints])


def rebalance_phase(config: dict) -> int:
    """The least common multiple of the configuration's whole-number ``*rebalance*`` periods (1 without one)."""
    periods = [v for k, v in config.items() if 'rebalance' in k and isinstance(v, int) and not isinstance(v, bool)
               and v > 1]
    return math.lcm(*periods) if periods else 1


def _safe(run: Callable[[], dict]) -> dict:
    try:
        return run()
    except Exception as error:  # a signal that cannot run on a cut panel is unchecked, never a pass
        return {'status': 'unchecked', 'reason': f'{type(error).__name__}: {error}'[:300]}


def check(signal: Signal, prices: dict, window: tuple[str, str], config: dict | None = None) -> dict:
    """Both checks of ``signal`` on ``prices`` over ``window``, and the overall ``status``."""
    config = config or {}
    try:
        full = signal(prices)
    except Exception as error:
        return {'status': 'unchecked', 'reason': f'{type(error).__name__}: {error}'[:300]}
    out = {'truncation': _safe(lambda: truncation(signal, prices, window, full)),
           'warmup': _safe(lambda: warmup(signal, prices, window, full, warmup_bars(config),
                                          rebalance_phase(config)))}
    states = {part['status'] for part in out.values()}
    out['status'] = 'fail' if 'fail' in states else 'unchecked' if 'unchecked' in states else 'pass'
    if out['status'] == 'unchecked':
        out['reason'] = '; '.join(f"{key}: {part['reason']}" for key, part in out.items() if 'reason' in part)
    return out


def failure(record: dict | None) -> str | None:
    """Why a recorded check blocks a holdout (one line), or None when it does not."""
    if not record or record.get('status') != 'fail':
        return None
    return '; '.join(f"{key} differs{' (start-dependent, not necessarily a leak)' if key == 'warmup' else ''} on {part['mismatched_count']} date(s) from {part['mismatched'][0]} "
                     f"(max gap {part['max_gap']} > {part['atol']:g})"
                     for key in ('truncation', 'warmup') if (part := record.get(key) or {}).get('status') == 'fail')


def main(argv: list[str] | None = None) -> int:
    """Read-only: the checks of each named experiment's selected configuration on its development panel, printed
    as JSON; nothing is written (``registry.develop`` records the check)."""
    import argparse
    import json

    from lab.research import registry
    ap = argparse.ArgumentParser(prog='python -m lab.research.lookahead', description=main.__doc__)
    ap.add_argument('names', nargs='+')
    for name in ap.parse_args(argv).names:
        try:
            record = registry.lookahead_record(name)
        except (Exception, SystemExit) as error:
            record = {'status': 'unchecked', 'reason': f'{type(error).__name__}: {error}'[:300]}
        print(json.dumps({'experiment': name, **record}, default=str), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

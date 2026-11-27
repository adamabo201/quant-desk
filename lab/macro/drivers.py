"""The economy data that sets a live sleeve's target today, as the sleeve's own rule reads it.

Most of the macro board (``lab.macro.board``) is backdrop for the analyst's prose: no order depends on it. This module serves
the part that does. Each live sleeve whose signal is an economic series (``RULES``: today the credit-spread filter)
gets one row: the latest observation its rule may use (the publication lag and staleness of ``credit_state``), the
level that flips it, which leg the rule wants, and the same in words. ``/api/macro`` serves the rows as ``drivers``,
the brief carries them as ``drivers``, and Markets leads with them.

The state is the strategy's own: ``reading`` evaluates the same median / earlier-observation test on the same usable
observation, and a test pins it to ``strategies.ls.credit_state``. Display and analyst context only: the trader reads
its targets from ``lab.trading.live``, never from here, and a sleeve acts only at its own rebalance.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

# strategy -> how its signal reads. ``risky`` while the series is below ``flip_at`` (the larger of its trailing median
# and its level ``fall`` observations earlier), else ``safe`` (strategies.ls.credit_filter).
RULES = {
    'credit_filter': {'label': 'Credit spread', 'what': "Moody's Baa less the 10-year Treasury",
                      'source': 'Moody\'s via FRED', 'url': 'https://fred.stlouisfed.org/series/{series}'},
}


def reading(spread: pd.Series, sessions: pd.DatetimeIndex, window: int, fall: int, lag: int, max_stale: int) -> dict:
    """The rule's view of ``spread`` at the last of ``sessions``: {date, value, median, before, flip_at, state, stale}.
    The usable observation is the latest dated d with the ``lag``-th session strictly after d at or before the last
    session; it is stale once more than ``max_stale`` sessions have passed since the session of d. ``state`` is
    'on' (below ``flip_at``), 'off', or 'unknown' (not warm, none usable, or stale: the rule then holds its safe leg)."""
    spread = spread.dropna().sort_index()
    out = {'date': None, 'value': None, 'median': None, 'before': None, 'flip_at': None, 'state': 'unknown', 'stale': False}
    if spread.empty or not len(sessions):
        return out
    median = spread.rolling(window, min_periods=window).median()
    before = spread.shift(fall)
    usable = sessions.searchsorted(spread.index.to_numpy(), side='right') + (lag - 1) <= len(sessions) - 1
    if not usable.any():
        return out
    i = int(usable.nonzero()[0][-1])
    d, v, m, b = spread.index[i], float(spread.iloc[i]), median.iloc[i], before.iloc[i]
    age = len(sessions) - 1 - int(sessions.searchsorted(d, side='left'))
    out.update(date=d.date().isoformat(), value=round(v, 2), stale=age > max_stale)
    if pd.isna(m) or pd.isna(b):
        return out
    flip = max(float(m), float(b))
    out.update(median=round(float(m), 2), before=round(float(b), 2), flip_at=round(flip, 2))
    if not out['stale']:
        out['state'] = 'on' if (v < m or v < b) else 'off'
    return out


def text(row: dict) -> str:
    """One line: 'Credit spread 1.72% (21 Oct) is below 1.85%, the larger of its 252-observation median and its level
    21 observations earlier: credit-spread-equity-filter wants SPY (BIL at or above it).'"""
    r, when = row['reading'], row['reading'].get('date') or 'date unavailable'
    head = f"{row['label']} {r['value']:.2f}% ({when})" if r.get('value') is not None else f"{row['label']} unavailable"
    if r['state'] == 'unknown':
        why = 'stale' if r.get('stale') else 'not warm' if r.get('value') is not None else 'no usable observation'
        return f"{head}: {why}, so {row['sleeve']} holds its safe leg {row['safe']}."
    side = 'below' if r['state'] == 'on' else 'at or above'
    want, other = (row['risky'], row['safe']) if r['state'] == 'on' else (row['safe'], row['risky'])
    return (f"{head} is {side} {r['flip_at']:.2f}%, the larger of its {row['window']}-observation median and its level "
            f"{row['fall']} observations earlier: {row['sleeve']} wants {want} ({other} on the other side), "
            f"checked every {row['rebalance']} sessions.")


def row(sleeve: str, strategy: str, fixed: dict, spread: pd.Series, sessions: pd.DatetimeIndex,
        allocation: float | None = None) -> dict:
    """A live sleeve's driver row from its fixed parameters (the experiment's ``[fixed]`` with its selection)."""
    rule, series = RULES[strategy], fixed.get('series', 'BAA10Y')
    out = {'sleeve': sleeve, 'strategy': strategy, 'label': rule['label'], 'what': rule['what'], 'series': series,
           'risky': fixed.get('risky', 'SPY'), 'safe': fixed.get('safe', 'BIL'), 'window': int(fixed.get('window', 252)),
           'fall': int(fixed.get('fall', 21)), 'rebalance': int(fixed.get('rebalance', 21)),
           'allocation': round(allocation, 4) if isinstance(allocation, (int, float)) else None,
           'source': rule['source'], 'url': rule['url'].format(series=series),
           'reading': reading(spread, sessions, int(fixed.get('window', 252)), int(fixed.get('fall', 21)),
                              int(fixed.get('publication_lag_sessions', 2)), int(fixed.get('max_stale_sessions', 10)))}
    # the rule's own publication lag, so a page marks a reading dated further back as late (#2842)
    out['reading']['lag_sessions'] = int(fixed.get('publication_lag_sessions', 2))
    out['wants'] = (out['risky'] if out['reading']['state'] == 'on' else out['safe'])
    out['text'] = text(out)
    return out


def sessions_through(now: datetime, n: int = 40) -> pd.DatetimeIndex:
    """The last ``n`` + 1 NYSE sessions through the latest closed one (``lab.desk.regime``'s calendar)."""
    from lab.desk.regime import last_closed_session, previous_sessions
    last = last_closed_session(now)
    return pd.DatetimeIndex(sorted(previous_sessions(last, n)) + [last])


def drivers(now: datetime | None = None, sleeves=None, loader=None) -> list[dict]:
    """A row for each live sleeve whose strategy is in ``RULES``. ``sleeves`` (``lab.trading.live.passing()``) and ``loader``
    (``lab.trading.live.live_fred``) are injectable; a sleeve whose read fails is left out, never raised."""
    now = now or datetime.now(timezone.utc)
    if sleeves is None or loader is None:
        from lab.trading import live
        sleeves = live.passing() if sleeves is None else sleeves
        loader = loader or live.live_fred
    out, sessions = [], None
    for exp in sleeves:
        if exp.strategy not in RULES:
            continue
        try:
            sessions = sessions if sessions is not None else sessions_through(now)
            out.append(row(exp.name, exp.strategy, exp.fixed, loader(exp.fixed.get('series', 'BAA10Y')), sessions,
                           getattr(exp, 'allocation', None)))
        except Exception:
            continue
    return out


def brief_text(rows: list[dict]) -> list[str]:
    return [r['text'] for r in rows or []]

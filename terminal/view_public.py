"""The public record's figures, each built as percentages and counts from what it is handed or reads for itself: the
paper sleeves' daily returns, the curve, drawdowns and rolling Sharpe, cash beside it, the expected band from the
holdouts, the reconciliation line, and the calibration of the AI's forecasts and ideas: moved out of
terminal/service.py (the split plan, #2491). terminal/service.py binds every name here back.
A leaf: it never imports service. public_record, which assembles them, reads the clock and decides what is served,
stays there with its allowlist."""

from datetime import datetime
from datetime import timedelta
from view_day import _ny
import math
import re
import traceback


PUBLIC_RECORD_MIN_SESSIONS = 20  # fewer sessions than this: the card says "too early", no return or curve


PAPER_UNIT = 10_000  # "per $10,000 of paper" (owner, #3245): a fixed illustration of the percent curve, never the account's own size


PUBLIC_RECORD_POINTS = 750  # the newest sessions each public row list carries (series, curve, drawdown, cash): three years


PUBLIC_SHARPE_WINDOW = 126  # sessions in the public rolling Sharpe; fewer: "too early: N of 126 sessions", no line


PUBLIC_DRAWDOWNS = 5  # the worst drawdowns the public record lists, deepest first


PUBLIC_CONE_BASIS = ("the band is what the live holdout-tested sleeves' holdouts said to expect: their daily holdout returns mixed "
                     'equally, mean plus and minus one and two standard deviations, compounded from the day the last of them went '
                     'live; a sleeve whose kill has latched leaves the band from the session after its kill, other sleeves that '
                     'trade beside them are in the line but not in the band, and it is not a forecast')


PUBLIC_CONE_MIN_WEEKS = 26  # holdout weeks two sleeves must share before their correlation is measured; fewer: counted as 1 (the wider band)


PUBLIC_CONE_Z = (-2, -1, 1, 2)  # the cone row's columns after the date: lo2, lo1, hi1, hi2


PUBLIC_RECONCILED_BASIS = ("the stock paper account's cash and every position against the broker's own paper record, one settled "
                           'day at a time; the crypto demo venues are not in it')


# Public calibration (#3355): how often the desk's AI calls came true, aggregate only. Under the minimum: "too few".
PUBLIC_CALIBRATION_MIN = 30   # scored calls a block needs before it shows a hit rate or a curve


PUBLIC_CALIBRATION_BINS = 5   # equal-width bins of the stated probability for the curve: 0-20%, ..., 80-100%


PUBLIC_CALIBRATION_BIN_MIN = 5  # a bin with fewer forecasts serves its count only: never one call's probability and outcome


PUBLIC_FORECASTS_BASIS = ("the desk's AI probability forecasts on Kalshi demo markets that have settled, each at its last "
                          'probability before settling; a hit is a forecast above 50% that settled yes or below 50% that '
                          'settled no (50% exactly is no call)')


PUBLIC_IDEAS_BASIS = ("the desk's AI trade ideas it approved, scored in shadow (never sized or sent) from the next close "
                      'over five closes after stressed costs; a hit is a positive return')


def _fill_days(series) -> dict[str, float]:
    """{New York trade date: the last available fill NAV that date} of one fill series; an unavailable point is skipped."""
    last: dict[str, float] = {}
    for at, nav in series:
        if isinstance(nav, (int, float)) and not isinstance(nav, bool) and math.isfinite(nav) and nav > 0:
            last[datetime.fromisoformat(str(at)).astimezone(_ny()).date().isoformat()] = float(nav)
    return last


def _record_days(valuations: dict) -> list[tuple[str, float]]:
    """(trade date, mean daily fill return across the sleeves that have one that day), oldest first. A sleeve's return
    is its last available fill NAV that date over its previous available one; an unavailable day gives no return."""
    by_day: dict[str, list[float]] = {}
    for sleeve in valuations.values():  # every sleeve in the ledger, killed or retired included, and its earlier epochs
        for series in [sleeve.get('fill') or [], *[e.get('fill') or [] for e in sleeve.get('epochs') or []]]:
            last = _fill_days(series)
            days = sorted(last)
            for prev, day in zip(days, days[1:]):
                by_day.setdefault(day, []).append(last[day] / last[prev] - 1)
    return [(day, sum(r) / len(r)) for day, r in sorted(by_day.items())]


def _public_cash(days: list[str]) -> list | None:
    """``cash`` in the public record: [date, cumulative 3-month T-bill %] on the newest ``PUBLIC_RECORD_POINTS`` record
    dates, simple interest since the first session as the curve counts (``lab.research.drift.accrual`` over the drift
    job's FRED DTB3 rows, the basis of ``alphas[].vs_tbills``). None when the job has not read the rates yet or they do not cover every date: never a partial line. Never a fetch."""
    from lab.research import drift
    cash = drift.accrual(drift.cached())
    start = datetime.fromisoformat(days[0]).toordinal()
    paid = [cash(start, datetime.fromisoformat(d).toordinal()) for d in days]
    if any(p is None for p in paid):
        return None
    return [[d, round(p * 100, 3)] for d, p in zip(days, paid)][-PUBLIC_RECORD_POINTS:]


def _record_rows(days: list[tuple[str, float]]) -> dict:
    """The ``ok`` fields of the public record from its (date, mean daily return) rows, all percent: the totals, best and
    worst day, ``months`` ([YYYY-MM, compounded %, sessions], every month) and, for the newest
    ``PUBLIC_RECORD_POINTS`` sessions, ``series`` ([date, day %]), ``curve`` ([date, cumulative % since the first
    session]), ``drawdown`` ([date, % below the running peak]) and ``cash`` (``_public_cash``); ``drawdowns``
    (``_public_drawdowns``) and ``rolling_sharpe`` (``_public_sharpe``). The page never sums."""
    level = peak = 1.0
    worst = 0.0
    curve, drawdown, months = [], [], {}
    for d, r in days:
        level *= 1 + r
        peak = max(peak, level)
        worst = min(worst, level / peak - 1)
        curve.append([d, round((level - 1) * 100, 3)])
        drawdown.append([d, round((level / peak - 1) * 100, 3)])
        month = months.setdefault(d[:7], [1.0, 0])
        month[0] *= 1 + r
        month[1] += 1
    tail = days[-PUBLIC_RECORD_POINTS:]
    returns = [r for _, r in days]
    cash = _public_cash([d for d, _ in days])
    return {'total_return_pct': round((level - 1) * 100, 2), 'max_drawdown_pct': round(worst * 100, 2),
            'up_days': sum(r > 0 for r in returns), 'down_days': sum(r < 0 for r in returns), 'as_of': days[-1][0],
            'best_day_pct': round(max(returns) * 100, 2), 'worst_day_pct': round(min(returns) * 100, 2),
            'series': [[d, round(r * 100, 3)] for d, r in tail], 'curve': curve[-PUBLIC_RECORD_POINTS:],
            'drawdown': drawdown[-PUBLIC_RECORD_POINTS:],
            'months': [[m, round((g - 1) * 100, 2), n] for m, (g, n) in sorted(months.items())],
            'cash': cash, 'per10k': [[d, round(PAPER_UNIT * (1 + p / 100))] for d, p in curve[-PUBLIC_RECORD_POINTS:]],
            'cash_per10k': None if cash is None else [[d, round(PAPER_UNIT * (1 + p / 100))] for d, p in cash],
            'drawdowns': _public_drawdowns(days), 'rolling_sharpe': _public_sharpe(days)}


def _public_drawdowns(days: list[tuple[str, float]]) -> list[dict]:
    """``drawdowns`` in the public record: the ``PUBLIC_DRAWDOWNS`` deepest peak-to-trough episodes of the compounded
    record, deepest first, each ``{peak, trough, recovery, depth_pct, sessions}``. ``peak`` is the last session at the
    running peak (the first session when the record opened below it), ``recovery`` the first session back at that peak
    or null ("not yet"), ``sessions`` the count from the peak to the recovery, or to the newest session while open."""
    level = peak = 1.0
    peak_at, episodes, open_ = -1, [], None
    for i, (_, r) in enumerate(days):
        level *= 1 + r
        if level >= peak:
            if open_ is not None:
                episodes.append({**open_, 'recovery': i})
                open_ = None
            peak, peak_at = level, i
        elif open_ is None or level / peak - 1 < open_['depth']:
            open_ = {'peak': peak_at, 'trough': i, 'depth': level / peak - 1}
    if open_ is not None:
        episodes.append({**open_, 'recovery': None})
    out = []
    for e in sorted(episodes, key=lambda e: e['depth'])[:PUBLIC_DRAWDOWNS]:
        end = len(days) - 1 if e['recovery'] is None else e['recovery']
        out.append({'peak': days[max(e['peak'], 0)][0], 'trough': days[e['trough']][0],
                    'recovery': None if e['recovery'] is None else days[e['recovery']][0],
                    'depth_pct': round(e['depth'] * 100, 2), 'sessions': end - e['peak']})
    return out


def _public_sharpe(days: list[tuple[str, float]]) -> dict:
    """``rolling_sharpe`` in the public record: ``{status, window, sessions, per_year, latest, series}``. ``series``
    ([date, ratio], newest ``PUBLIC_RECORD_POINTS``) is the Sharpe of the trailing ``PUBLIC_SHARPE_WINDOW`` daily returns
    as ``lab.research.metrics.sharpe`` counts it (mean over sample sd, times the root of ``per_year``, no risk-free
    rate); a flat window has none. Under the window it is ``early`` with ``latest`` and ``series`` null."""
    import pandas as pd
    from lab.research import metrics
    out = {'status': 'early', 'window': PUBLIC_SHARPE_WINDOW, 'sessions': len(days), 'per_year': None, 'latest': None, 'series': None}
    if len(days) < PUBLIC_SHARPE_WINDOW:
        return out
    r = pd.Series([v for _, v in days], index=pd.DatetimeIndex([d for d, _ in days]))
    per_year = metrics.periods_per_year(r.index)
    rolling = r.rolling(PUBLIC_SHARPE_WINDOW)
    sd = rolling.std()
    ratio = (rolling.mean() / sd.where(sd > 0) * math.sqrt(per_year)).dropna()
    series = [[d.date().isoformat(), round(float(v), 2)] for d, v in ratio.items()][-PUBLIC_RECORD_POINTS:]
    return out | {'status': 'ok', 'per_year': per_year, 'latest': series[-1][1] if series else None, 'series': series}


def _public_reconciliation() -> dict:
    """``reconciliation`` in the public record (#3263): ``{status, last_clean_day, basis}``. ``last_clean_day`` is the
    newest settled day whose kept verdict is clean (``lab.accounting.reconcile.last_clean_day``, the daily verdicts the
    account job keeps); ``status`` is ``ok`` with one, ``none`` when no kept verdict is clean yet, ``unavailable`` when
    the record could not be read; ``basis`` says what the check covers. Never a residual, an amount, a symbol or a reason."""
    from lab.accounting import reconcile
    try:
        day = reconcile.last_clean_day()
    except Exception:  # noqa: BLE001 - shown as unavailable, never as "none clean" and never as the record's failure
        traceback.print_exc()
        return {'status': 'unavailable', 'last_clean_day': None, 'basis': PUBLIC_RECONCILED_BASIS}
    return {'status': 'ok' if day else 'none', 'last_clean_day': day, 'basis': PUBLIC_RECONCILED_BASIS}


def _holdout_weeks(equity) -> dict[str, float]:
    """{ISO week: return from the week before} of a holdout equity curve as the results file keeps it (thinned points);
    only consecutive weeks give a return."""
    last = {}
    for row in equity or []:
        if isinstance(row, list) and len(row) == 2 and isinstance(row[1], (int, float)) and row[1] > 0:
            y, w, _ = datetime.fromisoformat(str(row[0])).date().isocalendar()
            last[(y, w)] = float(row[1])
    out = {}
    for (y, w), v in last.items():
        prev = datetime.fromisocalendar(y, w, 1).date() - timedelta(days=7)
        key = prev.isocalendar()[:2]
        if key in last:
            out[f'{y}-W{w:02d}'] = v / last[key] - 1
    return out


def _public_holdouts() -> dict[str, dict] | None:
    """{sleeve: {mu, sd, weeks}} for every sleeve ``lab.trading.live.passing`` trades, read from its results file
    (``lab.research.registry.load_state``, the holdout at base cost): the daily mean and standard deviation of its holdout
    returns (``sr_per_period`` and ``vol`` over the root of the periods per year that its ``sharpe`` implies, 252 or 365)
    and its weekly holdout returns (``_holdout_weeks``) for the correlations. None when a sleeve's holdout does not give
    them: the cone is then not drawn, never drawn from part of the mix. Never served: the names stay here."""
    from lab.trading import live
    from lab.research import registry
    out = {}
    for exp in live.passing():
        holdout = (registry.load_state(exp.name) or {}).get('holdout') or {}
        base = holdout.get('base') or {}
        sr, vol, sharpe = base.get('sr_per_period'), base.get('vol'), base.get('sharpe')
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (sr, vol, sharpe)) or not sr or vol <= 0:
            return None
        per_year = round((sharpe / sr) ** 2)
        if per_year not in (252, 365):
            return None
        sd = vol / math.sqrt(per_year)
        out[exp.name] = {'mu': sr * sd, 'sd': sd, 'weeks': _holdout_weeks(holdout.get('equity'))}
    return out


def _public_cone(valuations: dict, days: list[tuple[str, float]]) -> dict:
    """``live_from``, ``cone`` and ``cone_basis`` in the public record (#3262). ``live_from`` is the day the last of the
    live sleeves (``_public_holdouts``) with a fill series started its current one; a live sleeve with none is not in
    the curve and so not in the band. ``cone`` is
    [date, lo2, lo1, hi1, hi2], cumulative % on the ``curve``'s own scale, newest ``PUBLIC_RECORD_POINTS``: a point at
    ``live_from`` on the curve's level then (its last record date on or before it), then each later record date a live
    sleeve has a fill return on, that level compounded by the equal-weighted mix of the live sleeves' holdout daily returns, one draw for
    each later record date with the sleeves that had a fill return that day (a weekend is the crypto sleeves alone), at
    the mean less half the variance plus and minus 1 and 2 standard deviations of the sum. The mix's variance uses each
    pair's correlation of weekly holdout returns over the weeks both have (``PUBLIC_CONE_MIN_WEEKS``; fewer count as 1).
    A sleeve ``passing`` does not list (an AI or explore sleeve, a retired one) is in the line on the days it trades but
    never in the band: ``cone_basis`` says so. A live sleeve whose kill has latched (``state.json['killed']``, the trader's
    own record) has no return in the band after its kill's New York date: its flat days never widen it (#3339). Both
    null when a holdout cannot be read whole or no live sleeve has a fill series; ``public_record`` nulls them on any
    failure here too."""
    import statistics

    from lab.trading import live
    out = {'live_from': None, 'cone': None, 'cone_basis': PUBLIC_CONE_BASIS}
    stats = _public_holdouts()
    if not stats:
        return out
    killed = live._journal().get('killed') or {}
    returns, starts = {}, []
    for name in list(stats):
        dated = sorted(_fill_days((valuations.get(name) or {}).get('fill') or []))
        if not dated:  # a live sleeve with no fill series is not in the curve, so not in its band
            del stats[name]
            continue
        returns[name] = set(dated[1:])
        if (kill := killed.get(name)) is not None:  # latched: flat from the next session, out of the band
            until = datetime.fromisoformat(str(kill['at'])).astimezone(_ny()).date().isoformat()
            returns[name] = {d for d in returns[name] if d <= until}
        starts.append(dated[0])
    if not stats:
        return out
    out['live_from'] = max(starts)
    rho = {}
    for a in stats:
        for b in stats:
            shared = sorted(set(stats[a]['weeks']) & set(stats[b]['weeks']))
            x, y = [stats[a]['weeks'][w] for w in shared], [stats[b]['weeks'][w] for w in shared]
            try:
                rho[a, b] = 1.0 if a == b or len(shared) < PUBLIC_CONE_MIN_WEEKS else statistics.correlation(x, y)
            except statistics.StatisticsError:  # a flat holdout week series: no correlation to measure
                rho[a, b] = 1.0
    anchor = math.prod(1 + r for d, r in days if d <= out['live_from'])
    drift = var = 0.0
    rows = [[out['live_from'], *[round((anchor - 1) * 100, 3)] * len(PUBLIC_CONE_Z)]]  # the band opens on the curve
    for d, _ in days:
        mix = [n for n in stats if d in returns[n]] if d > out['live_from'] else []
        if not mix:
            continue
        mu = sum(stats[n]['mu'] for n in mix) / len(mix)
        # pairwise correlations over different weeks need not form a valid matrix: a negative variance counts as none
        v = max(0.0, sum(rho[a, b] * stats[a]['sd'] * stats[b]['sd'] for a in mix for b in mix) / len(mix) ** 2)
        drift += math.log1p(mu) - v / 2
        var += v
        rows.append([d, *(round((anchor * math.exp(drift + z * math.sqrt(var)) - 1) * 100, 3) for z in PUBLIC_CONE_Z)])
    return out | {'cone': rows[-PUBLIC_RECORD_POINTS:]}


def _public_age(as_of, now) -> tuple[float, str] | None:
    """(hours from ``as_of`` to ``now``, never below 0; its date): an ISO time as itself, an ISO date from the end of
    that New York day. None when ``as_of`` is missing, unreadable, a time with no zone or later than the end of today
    (a date from the future is a data fault, never "live")."""
    try:
        text = str(as_of)
        if len(text) == 10:
            day = datetime.fromisoformat(text)
            when = day.replace(tzinfo=_ny()) + timedelta(days=1)
        else:
            when = day = datetime.fromisoformat(text)
            if when.tzinfo is None:
                return None
        if when - now > timedelta(days=1):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, (now - when).total_seconds() / 3600), day.date().isoformat()


def _public_forecasts() -> dict:
    """``calibration.forecasts`` in the public record: ``{status, basis, n, hits, hit_pct, brier, bins, as_of}`` over
    the settled AI forecasts the bot serves (``lab.predmarkets.forecast_feed.serving``, read from disk). ``n`` counts
    the settled forecasts with a probability and a 0/1 outcome; ``ok`` from ``PUBLIC_CALIBRATION_MIN``, else
    ``early`` with ``n`` and ``as_of`` only. ``hits`` and ``hit_pct`` are over the ``calls`` that are not exactly
    50%; ``brier`` the mean squared error of all ``n``; ``bins`` [lo %, hi %, n, mean stated %, settled-yes %] for each
    non-empty bin (``lab.predmarkets.calibration.reliability_table``), the two percents null under
    ``PUBLIC_CALIBRATION_BIN_MIN`` forecasts. Never a market, ticker, question or thesis."""
    from lab.predmarkets import calibration, forecast_feed
    rows = [r for r in forecast_feed.serving().get('rows') or [] if isinstance(r, dict)]
    pairs, days = [], []
    for r in rows:
        if calibration._pairs([(r.get('probability'), r.get('outcome'))]):
            pairs.append((float(r['probability']), float(r['outcome'])))
            days.append(str(r.get('settled_at') or '')[:10])
    dated = sorted(d for d in days if re.fullmatch(r'\d{4}-\d\d-\d\d', d))
    out = {'status': 'early', 'basis': PUBLIC_FORECASTS_BASIS, 'n': len(pairs), 'calls': None, 'hits': None,
           'hit_pct': None, 'brier': None, 'bins': None, 'as_of': dated[-1] if dated else None}
    if len(pairs) < PUBLIC_CALIBRATION_MIN:
        return out
    calls = [(p, o) for p, o in pairs if p != 0.5]
    hits = sum((p > 0.5) == (o == 1) for p, o in calls)
    table = calibration.reliability_table(pairs, PUBLIC_CALIBRATION_BINS)
    return out | {'status': 'ok', 'calls': len(calls), 'hits': hits,
                  'hit_pct': round(hits / len(calls) * 100, 1) if calls else None,
                  'brier': round(sum(calibration.brier(p, o) for p, o in pairs) / len(pairs), 4),
                  'bins': [[round(b['bin'][0] * 100), round(b['bin'][1] * 100), b['n'],
                            *([round(b['mean_p'] * 100, 1), round(b['rate'] * 100, 1)] if b['n'] >= PUBLIC_CALIBRATION_BIN_MIN
                              else [None, None])] for b in table]}


def _public_ideas() -> dict:
    """``calibration.ideas`` in the public record: ``{status, basis, n, hits, hit_pct, as_of}`` over the AI's
    approved shadow ideas that are scored (``lab.analyst.shadow_ideas.read``; vetoed ones are not calls). ``ok`` from
    ``PUBLIC_CALIBRATION_MIN``, else ``early`` with ``n`` and ``as_of`` only. Never a symbol, side, thesis or return."""
    from lab.analyst import shadow_ideas
    ideas, scores = shadow_ideas.read()
    done = [scores[i['id']] for i in ideas if i.get('verdict') == 'approve' and i.get('id') in scores]
    returns = [(s['return_pct'], str(s.get('scored_at') or '')[:10]) for s in done
               if isinstance(s.get('return_pct'), (int, float)) and not isinstance(s.get('return_pct'), bool)
               and math.isfinite(s['return_pct'])]
    dated = sorted(d for _, d in returns if re.fullmatch(r'\d{4}-\d\d-\d\d', d))
    out = {'status': 'early', 'basis': PUBLIC_IDEAS_BASIS, 'n': len(returns), 'hits': None, 'hit_pct': None,
           'as_of': dated[-1] if dated else None}
    if len(returns) < PUBLIC_CALIBRATION_MIN:
        return out
    hits = sum(r > 0 for r, _ in returns)
    return out | {'status': 'ok', 'hits': hits, 'hit_pct': round(hits / len(returns) * 100, 1)}


def _public_calibration() -> dict:
    """``calibration`` in the public record: ``{min, forecasts, ideas}``; a block that fails to read is
    ``{status: unavailable}`` alone and never fails the record or the other block."""
    out = {'min': PUBLIC_CALIBRATION_MIN}
    for name, build in (('forecasts', _public_forecasts), ('ideas', _public_ideas)):
        try:
            out[name] = build()
        except Exception:  # noqa: BLE001 - an unread record is unavailable, never its text
            traceback.print_exc()
            out[name] = {'status': 'unavailable'}
    return out

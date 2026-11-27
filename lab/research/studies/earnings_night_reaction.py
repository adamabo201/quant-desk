"""Study for queue row 87: the first after-hours reaction to an earnings 8-K, traded to the next open (#3446).

Pre-registered in ``lab/experiments/earnings-night-reaction.toml`` (2026-11-15, #2945); its notes hold every rule and
this module adds none. Where the toml is silent, the narrowest reading, stated here:

* Sessions are SPY's Alpaca daily bars. An early-close day (3 July, 24 December, the day after Thanksgiving, when a
  session) has its regular close at 13:00, so it gives no event and no control night.
* Events: ``earnings_drift_data.earnings_events`` (8-K item 2.02, the first per 20 calendar days of all such 8-Ks),
  then acceptance minute a in [16:00, 18:30] ET on a session, the ticker a member that day, and a next session inside
  the window. Two share classes of one registrant (GOOG and GOOGL) are two names, as in the membership file.
* The signal's late bar is the last name (and SPY) bar starting in [a + 25, a + 29]; the close bar is the one starting
  15:59 ET exactly. VWAP is sum(vw x v) / sum(v) over the bars starting a + 30 to a + 34. The exit is the open of the
  next session's bar starting 09:30 exactly; no such bar, no trade.
* Net per event = side x (exit / entry - 1) - 35 bp (25 bp entry, 10 bp exit, stressed) - one night's borrow on a
  short (registry.BORROW['stock'] / 252), whatever the calendar gap to the next session.
* Control nights: for an event on session k, sessions k - 120 .. k - 1 that are not early closes and on which the
  ticker has no 8-K or 8-K/A accepted from 16:00 ET that day to 09:30 ET the next session; a = 16:00, so the signal is
  15:59 -> [16:25, 16:29], the entry the 16:30-16:34 VWAP and the side the control night's own move (never the event's:
  the #3441 rule in lab/experiments/AGENTS.md). Membership on the control night is not required.
* Date-clustered t: per-event values averaged per entry session, then mean / (sd / sqrt(dates)) of those means; the
  event-minus-control t is formed the same way.
* The sleeve's P&L of a night is booked on its entry session.

Usage (on the owner's PC, through ops/pc/research_local.sh):
    python -m lab.research.studies.earnings_night_reaction --size         # counts and estimated hours, no minute bar
    python -m lab.research.studies.earnings_night_reaction --fetch-only   # download the dev window's minutes
    python -m lab.research.studies.earnings_night_reaction --coverage     # per-year coverage, before any trial
    python -m lab.research.studies.earnings_night_reaction                # develop (records the 4 trials)
    python -m lab.research.studies.earnings_night_reaction --holdout      # the one forward look, on or after look_after
"""
from __future__ import annotations

import argparse
import json
import math
import os
from datetime import date, datetime, time, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.data import loaders as data
from lab.research import cash_hurdle, metrics, registry
from lab.research.studies import earnings_drift_data as edd
from lab.research.studies import overnight_perp_lead as opl
from lab.research.studies import stock_trend_247_price as st
from lab.research.studies import tokenized_gap_live_rule as tg

EXPERIMENT = "earnings-night-reaction"
STUDY = "earnings_night_reaction"
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
COVERAGE = RESULTS / f"{STUDY}_coverage.json"
CACHE = data.CACHE / "earnings_night"
NY = tg.NY
CALENDAR = tg.CALENDAR
SESSIONS_PER_YEAR = 252
CLOSE_BAR = time(15, 59)
OPEN_BAR = time(9, 30)
CONTROL_A = time(16, 0)
SIGNAL_SLACK = 5          # the late bar may start up to 4 minutes before a + signal_minutes - 1
CAL_LEAD_DAYS = 190       # calendar days of sessions before a window: room for 120 control sessions
CHUNK = 200               # symbols per multi-symbol request
SPY_KEEP = (time(15, 55), time(18, 59))
EST_SECONDS_PER_REQUEST = 0.8
MAX_HOURS = 12.0


def _clock(s: str) -> time:
    h, m = (int(x) for x in s.split(":"))
    return time(h, m)


def spec() -> dict:
    """The toml's fixed rules and grid. Refuses a deflation family member with no committed toml, an annualisation for
    a name outside the family, or a grid other than follow/fade x thresholds."""
    exp = registry.Experiment.load(EXPERIMENT)
    f = dict(exp.fixed)
    family = list(f["deflation_family"])
    unknown = [n for n in family if not (registry.EXPERIMENTS / f"{n}.toml").exists()]
    stray = [n for n in f["deflation_annualisation"] if n not in family]
    if unknown or stray:
        raise SystemExit(f"{EXPERIMENT}: unknown experiments in the deflation family {unknown or stray}")
    grid = dict(exp.grid)
    if sorted(grid) != ["direction", "threshold"] or not set(grid["direction"]) <= {"follow", "fade"}:
        raise SystemExit(f"{EXPERIMENT}: unexpected grid {grid}")
    return {
        "dev": list(exp.dev), "holdout": list(exp.holdout),
        "acceptance_window": tuple(_clock(x) for x in f["acceptance_window_et"]),
        "signal_minutes": int(f["signal_minutes"]), "entry_minutes": int(f["entry_window_minutes"]),
        "sleeve_usd": float(f["sleeve_usd"]), "max_name_weight": float(f["max_name_weight"]),
        "max_volume_share": float(f["max_volume_share"]),
        "entry_cost": float(f["entry_cost_bps"]) * float(f["cost_stress"]) / 1e4,
        "exit_cost": float(f["exit_cost_bps"]) * float(f["cost_stress"]) / 1e4,
        "borrow_night": registry.BORROW["stock"] / SESSIONS_PER_YEAR,
        "control_lookback": int(f["control_lookback_sessions"]),
        "min_controlled_events": int(f["min_controlled_events"]), "min_coverage": float(f["min_coverage"]),
        "min_excess_over_cash": float(f["min_excess_over_cash"]),
        "develop_t": float(f["develop_t"]), "holdout_t": float(f["holdout_t"]),
        "control_t_develop": float(f["control_t_develop"]), "control_t_holdout": float(f["control_t_holdout"]),
        "min_dev_events": int(f["min_dev_events"]), "min_holdout_events": int(f["min_holdout_events"]),
        "holdout_max_dd": float(f["holdout_max_dd"]), "look_after": date.fromisoformat(f["look_after"]),
        "deflation_family": family, "deflation_annualisation": dict(f["deflation_annualisation"]),
        "grid": [{"direction": d, "threshold": float(t)} for d in grid["direction"] for t in grid["threshold"]],
    }


# --- clock and events -------------------------------------------------------------------------------------------

def _at(day: pd.Timestamp, t: time) -> pd.Timestamp:
    return pd.Timestamp(day).normalize() + pd.Timedelta(hours=t.hour, minutes=t.minute)


def _min(n: int) -> pd.Timedelta:
    return pd.Timedelta(minutes=n)


def early_close(day: pd.Timestamp) -> bool:
    """An NYSE 13:00 close: 3 July, 24 December, or the Friday after the fourth Thursday of November (given the day is
    a session; a 3 July or 24 December that is a Friday is the observed holiday and never a session)."""
    d = pd.Timestamp(day)
    return ((d.month, d.day) in {(7, 3), (12, 24)}
            or (d.month == 11 and d.weekday() == 4 and 23 <= d.day <= 29))


def _ny_naive(accepted: pd.Series) -> pd.Series:
    """EDGAR acceptanceDateTime (UTC) as New York wall time, as earnings_drift_data.earnings_events."""
    return (pd.to_datetime(accepted.astype(str).str.replace("Z", "", regex=False).str[:19]).dt.tz_localize("UTC")
            .dt.tz_convert(NY).dt.tz_localize(None))


def eight_k_times(sub: pd.DataFrame) -> np.ndarray:
    """Every 8-K and 8-K/A acceptance time of a registrant, New York wall time, sorted (the control's no-filing rule)."""
    x = sub[sub["form"].isin(["8-K", "8-K/A"])]
    return np.sort(_ny_naive(x["accepted"]).to_numpy(dtype="datetime64[ns]")) if len(x) else \
        np.array([], dtype="datetime64[ns]")


def events(sub: pd.DataFrame, member, sessions: pd.DatetimeIndex, window: list[str], cfg: dict,
           dedupe: bool = True) -> pd.DataFrame:
    """One name's events in ``window``: earnings_events' 8-K 2.02 releases whose acceptance minute a lies in the
    acceptance window on a session that is not an early close, the name a member that day (``member(day)``), and a
    next session inside the window. Columns: day, a, next_session, k (the session's position in ``sessions``).
    ``dedupe=False`` skips earnings_events' one-per-20-days rule (only to count what that rule suppresses)."""
    lo, hi = cfg["acceptance_window"]
    start, end = pd.Timestamp(window[0]), pd.Timestamp(window[1])
    if dedupe:
        accepted = edd.earnings_events(sub)["accepted"]
    else:
        x = sub[(sub["form"] == "8-K") & sub["items"].str.contains(r"(?:^|,)\s*2\.02", regex=True)]
        accepted = _ny_naive(x["accepted"]) if len(x) else []
    rows = []
    for acc in accepted:
        a = pd.Timestamp(acc).floor("min")
        day = a.normalize()
        if not lo <= a.time() <= hi or not start <= day <= end or day not in sessions or early_close(day):
            continue
        k = sessions.get_loc(day)
        if k + 1 >= len(sessions) or sessions[k + 1] > end or not member(day):
            continue
        rows.append({"day": day, "a": a, "next_session": sessions[k + 1], "k": int(k)})
    return pd.DataFrame(rows, columns=["day", "a", "next_session", "k"])


def suppressed_days(sub: pd.DataFrame, member, sessions: pd.DatetimeIndex, window: list[str], cfg: dict,
                    kept: pd.DataFrame) -> list[pd.Timestamp]:
    """Days of after-hours 8-K 2.02 filings that would be events but for the one-per-20-days rule (counts only, the
    review's check on the dedupe reading, #3455)."""
    every = events(sub, member, sessions, window, cfg, dedupe=False)
    have = set(kept["a"]) if len(kept) else set()
    return [d for d, a in zip(every["day"], every["a"]) if a not in have]


def has_filing(times: np.ndarray, night: pd.Timestamp, next_session: pd.Timestamp) -> bool:
    """An 8-K accepted from 16:00 ET of ``night`` to 09:30 ET of the next session (both ends included)."""
    lo, hi = np.datetime64(_at(night, CONTROL_A)), np.datetime64(_at(next_session, OPEN_BAR))
    i = np.searchsorted(times, lo, side="left")
    return bool(i < len(times) and times[i] <= hi)


def control_nights(k: int, sessions: pd.DatetimeIndex, times: np.ndarray, lookback: int) -> list[int]:
    """Positions of the control nights of an event on session ``k``: the ``lookback`` sessions before it that are not
    early closes and carry no 8-K of the name from 16:00 that day to the next 09:30."""
    return [j for j in range(max(0, k - lookback), k)
            if not early_close(sessions[j]) and not has_filing(times, sessions[j], sessions[j + 1])]


# --- one night ---------------------------------------------------------------------------------------------------

def parse_bars(rows: list[dict]) -> pd.DataFrame:
    """Alpaca 1-minute bars to a frame (o, c, v, vw) indexed by each bar's start in New York wall time."""
    if not rows:
        return pd.DataFrame(columns=["o", "c", "v", "vw"], index=pd.DatetimeIndex([]), dtype=float)
    idx = pd.to_datetime([r["t"] for r in rows], utc=True).tz_convert(NY).tz_localize(None)
    f = pd.DataFrame({"o": [float(r["o"]) for r in rows], "c": [float(r["c"]) for r in rows],
                      "v": [float(r.get("v") or 0) for r in rows],
                      "vw": [float(r.get("vw") or r["c"]) for r in rows]}, index=idx).sort_index()
    return f[~f.index.duplicated(keep="last")]


def _exact(bars: pd.DataFrame, ts: pd.Timestamp, col: str) -> float | None:
    if ts in bars.index:
        v = bars.at[ts, col]
        return float(v) if pd.notna(v) else None
    return None


def _last_close(bars: pd.DataFrame, lo: pd.Timestamp, hi: pd.Timestamp) -> float | None:
    f = bars.loc[lo:hi]
    return float(f["c"].iloc[-1]) if len(f) else None


def reaction(name: pd.DataFrame, spy: pd.DataFrame, a: pd.Timestamp, minutes: int = 30) -> float | None:
    """The name's move from the 15:59 ET bar's close to the last bar starting in [a + minutes - 5, a + minutes - 1],
    minus SPY's over the same two bars. None when either has no 15:59 bar or no bar in that span."""
    close_t = _at(a, CLOSE_BAR)
    lo, hi = a + _min(minutes - SIGNAL_SLACK), a + _min(minutes - 1)
    n0, s0 = _exact(name, close_t, "c"), _exact(spy, close_t, "c")
    n1, s1 = _last_close(name, lo, hi), _last_close(spy, lo, hi)
    if None in (n0, s0, n1, s1) or n0 <= 0 or s0 <= 0:
        return None
    return (n1 / n0 - 1) - (s1 / s0 - 1)


def entry_vwap(name: pd.DataFrame, a: pd.Timestamp, minutes: int = 30, width: int = 5) -> float | None:
    """The VWAP of the bars starting a + minutes to a + minutes + width - 1; None without a trade."""
    f = name.loc[a + _min(minutes):a + _min(minutes + width - 1)]
    v = float(f["v"].sum()) if len(f) else 0.0
    return float((f["vw"] * f["v"]).sum()) / v if v > 0 else None


def dollar_volume(name: pd.DataFrame, a: pd.Timestamp, minutes: int = 30) -> float:
    """Dollars traded in the bars starting a to a + minutes - 1 (the capacity cap's base)."""
    f = name.loc[a:a + _min(minutes - 1)]
    return float((f["vw"] * f["v"]).sum()) if len(f) else 0.0


def exit_open(name: pd.DataFrame, next_session: pd.Timestamp) -> float | None:
    """The open of the next session's bar starting 09:30 ET."""
    return _exact(name, _at(next_session, OPEN_BAR), "o")


def night(name: pd.DataFrame, spy: pd.DataFrame, a: pd.Timestamp, next_session: pd.Timestamp, cfg: dict) -> dict:
    """Everything the rule reads of one name's night, and the coverage flags of the toml's coverage step."""
    m, w = cfg["signal_minutes"], cfg["entry_minutes"]
    return {"reaction": reaction(name, spy, a, m), "entry": entry_vwap(name, a, m, w),
            "exit": exit_open(name, next_session), "dollar_volume": dollar_volume(name, a, m),
            "has_signal_bar": bool(len(name.loc[a + _min(m - SIGNAL_SLACK):a + _min(m - 1)])),
            "has_close_bar": _at(a, CLOSE_BAR) in name.index,
            "has_exit_bar": _at(next_session, OPEN_BAR) in name.index}


def trade(n: dict, direction: str, threshold: float, cfg: dict) -> dict | None:
    """One night traded by the rule: side sign(reaction) to follow, the opposite to fade, when |reaction| >= threshold
    and there is an entry and an exit. Net of 35 bp and, on a short, one night's borrow."""
    r, entry, ex = n.get("reaction"), n.get("entry"), n.get("exit")
    if r is None or entry is None or ex is None or any(isinstance(x, float) and math.isnan(x) for x in (r, entry, ex)):
        return None
    if abs(r) < threshold or r == 0:
        return None
    side = (1 if r > 0 else -1) * (1 if direction == "follow" else -1)
    net = side * (ex / entry - 1) - cfg["entry_cost"] - cfg["exit_cost"] - (cfg["borrow_night"] if side < 0 else 0.0)
    return {"side": side, "gross": side * (ex / entry - 1), "net": net}


# --- the book and statistics ------------------------------------------------------------------------------------

def book(trades: list[dict], sessions: pd.DatetimeIndex, cfg: dict) -> pd.Series:
    """The sleeve's daily return on ``sessions``: each trade's notional min(10% of the sleeve, 2% of its dollar volume),
    a night's notionals scaled pro rata when they sum above the sleeve, P&L booked on the entry session, 0 on a night
    with no trade."""
    s = cfg["sleeve_usd"]
    daily = pd.Series(0.0, index=sessions)
    by_day: dict[pd.Timestamp, list[tuple[float, float]]] = {}
    for t in trades:
        notional = min(cfg["max_name_weight"] * s, cfg["max_volume_share"] * float(t["dollar_volume"]))
        by_day.setdefault(pd.Timestamp(t["day"]), []).append((notional, float(t["net"])))
    for day, legs in by_day.items():
        gross = sum(n for n, _ in legs)
        scale = min(1.0, s / gross) if gross > 0 else 0.0
        if day in daily.index:
            daily.loc[day] = sum(n * scale * r for n, r in legs) / s
    return daily


def clustered(values: pd.Series) -> dict:
    """Mean per event and the date-clustered t: per-event values averaged per date, then the t of those means."""
    values = values.dropna()
    if not len(values):
        return {"n": 0, "dates": 0, "mean_bp": 0.0, "t": 0.0}
    per = values.groupby(level=0).mean()
    sd = float(per.std()) if len(per) > 1 else 0.0
    t = float(per.mean()) / (sd / math.sqrt(len(per))) if sd > 0 else 0.0
    return {"n": int(len(values)), "dates": int(len(per)), "mean_bp": round(float(values.mean()) * 1e4, 3),
            "t": round(t, 3)}


def run_config(ds: dict, window: list[str], direction: str, threshold: float, cfg: dict) -> dict:
    """One grid point on one window: per-event nets, event minus mean control, the sleeve's daily series and stats."""
    ev, ctl = ds["events"], ds["controls"]
    sessions = pd.DatetimeIndex(ds["sessions"])
    sessions = sessions[(sessions >= pd.Timestamp(window[0])) & (sessions <= pd.Timestamp(window[1]))]
    ctl_by = {i: g for i, g in ctl.groupby("event_id")} if len(ctl) else {}
    trades, nets, diffs = [], {}, {}
    for i, e in ev.iterrows():
        if not pd.Timestamp(window[0]) <= pd.Timestamp(e["day"]) <= pd.Timestamp(window[1]):
            continue
        tr = trade(e.to_dict(), direction, threshold, cfg)
        if tr is None:
            continue
        trades.append({"day": e["day"], "net": tr["net"], "dollar_volume": e["dollar_volume"]})
        nets[(pd.Timestamp(e["day"]), i)] = tr["net"]
        cs = [trade(c, direction, threshold, cfg) for c in ctl_by[e["event_id"]].to_dict("records")] \
            if e["event_id"] in ctl_by else []
        cs = [c["net"] for c in cs if c is not None]
        if cs:
            diffs[(pd.Timestamp(e["day"]), i)] = tr["net"] - sum(cs) / len(cs)

    def series(d):
        return pd.Series(list(d.values()), index=pd.DatetimeIndex([k[0] for k in d]), dtype=float)
    daily = book(trades, sessions, cfg)
    return {"daily": daily, "net": clustered(series(nets)), "control": clustered(series(diffs)), **opl.stats(daily)}


def family_srs(cfg: dict) -> list[float]:
    """Per-period Sharpes of this experiment's and its deflation family's distinct trials (the toml's notes)."""
    out = []
    for row in registry.family_rows(EXPERIMENT, cfg["deflation_family"]):
        if row.get("sr_per_period") is not None:
            out.append(float(row["sr_per_period"]))
        elif row.get("sharpe") is not None and row.get("experiment") in cfg["deflation_annualisation"]:
            out.append(float(row["sharpe"]) / math.sqrt(cfg["deflation_annualisation"][row["experiment"]]))
        else:
            raise SystemExit(f"{EXPERIMENT}: a trial of {row.get('experiment')} has no per-period Sharpe")
    return out


def _sr_per_period(daily: pd.Series) -> float | None:
    sd = float(daily.std())
    return round(float(daily.mean()) / sd, 6) if len(daily) > 1 and sd > 0 else None


# --- coverage ---------------------------------------------------------------------------------------------------

def coverage(ev: pd.DataFrame, window: list[str], min_coverage: float) -> dict:
    """Per year of ``window``: the events found and the share with a name bar in [a + 25, a + 29], a 15:59 ET bar and
    a 09:30 exit bar; the uncovered tickers by name, those that left the index marked. Counts only, never a return."""
    years = range(int(window[0][:4]), int(window[1][:4]) + 1)
    out, ok = {}, True
    for y in years:
        e = ev[pd.DatetimeIndex(ev["day"]).year == y] if len(ev) else ev
        n = int(len(e))
        cov = e["has_signal_bar"] & e["has_close_bar"] & e["has_exit_bar"] if n else pd.Series(dtype=bool)
        share = round(float(cov.mean()), 4) if n else None   # a dev year with no event is a data problem too
        missed = e[~cov] if n else e
        out[str(y)] = {"events": n, "covered": int(cov.sum()) if n else 0, "share": share,
                       "uncovered_tickers": sorted(set(missed["ticker"])) if n else [],
                       "left_index": sorted(set(missed[missed["left_index"].astype(bool)]["ticker"])) if n else []}
        ok = ok and share is not None and share >= min_coverage
    return {"by_year": out, "passed": ok}


# --- data -------------------------------------------------------------------------------------------------------

def _utc(ts: pd.Timestamp) -> str:
    return pd.Timestamp(ts).tz_localize(NY).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(symbols: list[str], start: pd.Timestamp, end: pd.Timestamp, asof: str | None = None) -> dict[str, list]:
    """Alpaca SIP 1-minute bars (adjustment all, extended hours) of ``symbols`` from ``start`` to ``end`` (New York
    wall times, both included), every page, through stock_trend_247_price's paced and 429-retried request."""
    out: dict[str, list] = {s: [] for s in symbols}
    token = None
    while True:
        q = {"symbols": ",".join(symbols), "timeframe": "1Min", "start": _utc(start), "end": _utc(end),
             "feed": "sip", "adjustment": "all", "limit": 10000, **({"asof": asof} if asof else {}),
             **({"page_token": token} if token else {})}
        body = st._get(q)
        for sym, rows in (body.get("bars") or {}).items():
            out.setdefault(sym, []).extend(rows)
        token = body.get("next_page_token")
        if not token:
            return out


def _frame(rows_by_sym: dict[str, list], keep) -> pd.DataFrame:
    parts = []
    for sym, rows in rows_by_sym.items():
        f = parse_bars(rows)
        f = f[[bool(keep(t)) for t in f.index]] if len(f) else f
        if len(f):
            parts.append(f.assign(sym=sym).rename_axis("t").reset_index())
    cols = ["sym", "t", "o", "c", "v", "vw"]
    return pd.concat(parts, ignore_index=True)[cols] if parts else pd.DataFrame(columns=cols)


def _write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    frame.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def calendar(window: list[str], fetch_ok: bool) -> pd.DatetimeIndex:
    """SPY's Alpaca sessions from CAL_LEAD_DAYS before the window to its last day (cached per window)."""
    path = CACHE / f"calendar-{window[0]}-{window[1]}.json"
    if not path.exists():
        if not fetch_ok:
            raise SystemExit(f"{EXPERIMENT}: no cached calendar for {window}; run --fetch-only first")
        lo = pd.Timestamp(window[0]) - pd.Timedelta(days=CAL_LEAD_DAYS)
        rows = st.fetch([CALENDAR], "1Day", _utc(lo), _utc(_at(pd.Timestamp(window[1]), time(16, 0))))[CALENDAR]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows), encoding="utf-8")
    days = tg.parse_daily(json.loads(path.read_text(encoding="utf-8"))).index
    return pd.DatetimeIndex(days[days <= pd.Timestamp(window[1])])


def plan(cfg: dict, window: list[str]) -> dict:
    """Sessions, events, each event's control nights and the minutes to request per night, from EDGAR and the
    membership file only (no minute bar)."""
    sessions = calendar(window, fetch_ok=True)
    end = pd.Timestamp(window[1])
    uni = edd.build_universe(end)
    ev_parts, unresolved, times, suppressed = [], [], {}, {}
    for ticker, info in sorted(uni["tickers"].items()):
        if not info.get("cik"):
            unresolved.append(ticker)
            continue
        sub = edd.submissions(int(info["cik"]))
        spans = [(pd.Timestamp(a), pd.Timestamp(b) if b else end + pd.Timedelta(days=1)) for a, b in info["spans"]]
        member = (lambda d, s=spans: any(a <= d < b for a, b in s))
        e = events(sub, member, sessions, window, cfg)
        for y in pd.DatetimeIndex(suppressed_days(sub, member, sessions, window, cfg, e)).year:
            suppressed[str(y)] = suppressed.get(str(y), 0) + 1
        if len(e):
            ev_parts.append(e.assign(ticker=ticker, left_index=all(b is not None for _, b in info["spans"])))
            times[ticker] = eight_k_times(sub)
    ev = (pd.concat(ev_parts, ignore_index=True) if ev_parts else
          pd.DataFrame(columns=["day", "a", "next_session", "k", "ticker", "left_index"]))
    ev = ev.sort_values(["day", "ticker"]).reset_index(drop=True)
    ev["event_id"] = range(len(ev))
    nights: dict[int, dict] = {}
    pairs = []
    for e in ev.itertuples():
        nights.setdefault(e.k, {"event": {}, "control": set()})["event"][e.ticker] = e.a
        for j in control_nights(e.k, sessions, times[e.ticker], cfg["control_lookback"]):
            nights.setdefault(j, {"event": {}, "control": set()})["control"].add(e.ticker)
            pairs.append((e.event_id, j))
    return {"sessions": sessions, "events": ev, "nights": nights, "pairs": pairs, "unresolved": unresolved,
            "members_sha256": uni.get("members_sha256"), "suppressed_by_dedupe": dict(sorted(suppressed.items()))}


def _night_meta(day: pd.Timestamp) -> tuple[Path, Path]:
    d = pd.Timestamp(day).strftime("%Y-%m-%d")
    return CACHE / "nights" / f"{d}.parquet", CACHE / "nights" / f"{d}.json"


def fetch_night(day: pd.Timestamp, next_session: pd.Timestamp, need: dict, cfg: dict) -> None:
    """Download what one night lacks: per event name, 15:55 ET to the next 09:30 bar (keeping 15:59, [a, a + 34] and
    09:30); for the control names, in chunks of CHUNK, 15:59-16:34 (keeping 15:59 and 16:25-16:34) and the next 09:30
    bar. When Alpaca returns nothing for the night's whole control set the run stops before the night is stored; a
    name with no bar (an event name, or some control names) is stored as requested (a coverage miss, or no control)."""
    path, meta_path = _night_meta(day)
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {"event": [], "control": []}
    ev = {s: a for s, a in need["event"].items() if s not in meta["event"]}
    ctl = sorted(s for s in need["control"] if s not in meta["control"])
    if not ev and not ctl:
        return
    m, w = cfg["signal_minutes"], cfg["entry_minutes"]
    exit_t, close_t = _at(next_session, OPEN_BAR), _at(day, CLOSE_BAR)
    asof = pd.Timestamp(day).strftime("%Y-%m-%d")
    parts = []
    for sym, a in sorted(ev.items()):
        a = pd.Timestamp(a)
        rows = fetch([sym], _at(day, time(15, 55)), exit_t + pd.Timedelta(seconds=59), asof)
        parts.append(_frame({sym: rows.get(sym, [])},
                            lambda t, a=a: t == close_t or t == exit_t or a <= t <= a + _min(m + w - 1)))
    lo, hi = _at(day, CONTROL_A) + _min(m - SIGNAL_SLACK), _at(day, CONTROL_A) + _min(m + w - 1)
    evening: dict[str, list] = {}
    for i in range(0, len(ctl), CHUNK):   # "missing session" is judged over the night's whole control set (#3455)
        chunk = ctl[i:i + CHUNK]
        rows = fetch(chunk, close_t, hi + pd.Timedelta(seconds=59), asof)
        evening.update({s: rows.get(s, []) for s in chunk})
    if ctl and not any(evening.values()):
        raise SystemExit(f"{EXPERIMENT}: Alpaca returned no 15:59-16:34 bar for any of {len(ctl)} control names on "
                         f"{asof}; missing session, nothing stored for it")
    if ctl:
        parts.append(_frame(evening, lambda t: t == close_t or lo <= t <= hi))
    if ctl:
        rows = fetch(ctl, exit_t, exit_t + pd.Timedelta(seconds=59), asof)
        if not any(rows.get(s) for s in ctl):
            raise SystemExit(f"{EXPERIMENT}: Alpaca returned no 09:30 bar for any control name after {asof}; "
                             "missing session, nothing stored for it")
        parts.append(_frame({s: rows.get(s, []) for s in ctl}, lambda t: t == exit_t))
    old = pd.read_parquet(path) if path.exists() else None
    frame = pd.concat([x for x in [old, *parts] if x is not None and len(x)], ignore_index=True) \
        if any(x is not None and len(x) for x in [old, *parts]) else pd.DataFrame(columns=["sym", "t", "o", "c", "v", "vw"])
    frame = frame.drop_duplicates(["sym", "t"], keep="last").sort_values(["sym", "t"])
    _write_parquet(frame, path)
    meta = {"fetched": meta.get("fetched") or date.today().isoformat(),
            "event": sorted(set(meta["event"]) | set(ev)), "control": sorted(set(meta["control"]) | set(ctl))}
    meta_path.write_text(json.dumps(meta), encoding="utf-8")


def spy_minutes(sessions: pd.DatetimeIndex, window: list[str], fetch_ok: bool) -> pd.DataFrame:
    """SPY's 15:55-18:59 ET minutes over the sessions, fetched one calendar month at a time (never past the
    window's last day at 18:59 ET) and cached per month."""
    end = _at(pd.Timestamp(window[1]), SPY_KEEP[1]) + pd.Timedelta(seconds=59)
    parts = []
    for month in sorted({d.strftime("%Y-%m") for d in sessions}):
        lo = pd.Timestamp(f"{month}-01")
        hi = min(lo + pd.offsets.MonthEnd(0) + pd.Timedelta(hours=23, minutes=59, seconds=59), end)
        path = CACHE / "spy" / f"{month}-{hi:%Y-%m-%d}.parquet"
        if not path.exists():
            if not fetch_ok:
                raise SystemExit(f"{EXPERIMENT}: SPY minutes of {month} are not cached; run --fetch-only first")
            rows = fetch([CALENDAR], lo, hi).get(CALENDAR, [])
            if not rows:
                raise SystemExit(f"{EXPERIMENT}: Alpaca returned no SPY minute in {month}; nothing stored")
            _write_parquet(_frame({CALENDAR: rows}, lambda t: SPY_KEEP[0] <= t.time() <= SPY_KEEP[1]), path)
        parts.append(pd.read_parquet(path))
    spy = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["sym", "t", "o", "c", "v", "vw"])
    return spy.drop_duplicates("t").set_index("t").sort_index()[["o", "c", "v", "vw"]]


def load_dataset(cfg: dict, window: list[str], fetch_ok: bool = False) -> dict:
    """The window's events with the minutes each night's rule reads, and every event's control nights, as frames.
    ``fetch_ok`` downloads what the cache lacks; otherwise a missing night stops the run."""
    p = plan(cfg, window)
    sessions, ev = p["sessions"], p["events"]
    spy = spy_minutes(sessions[sorted(p["nights"])] if p["nights"] else sessions[:0], window, fetch_ok)
    measured: dict[tuple[str, int], dict] = {}
    ev_rows = []
    for j in sorted(p["nights"]):
        need, day = p["nights"][j], sessions[j]
        nxt = sessions[j + 1]
        path, meta_path = _night_meta(day)
        if fetch_ok:
            fetch_night(day, nxt, need, cfg)
        if not meta_path.exists():
            raise SystemExit(f"{EXPERIMENT}: the night of {day.date()} is not cached; run --fetch-only first")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        lacking = (set(need["event"]) - set(meta["event"])) | (need["control"] - set(meta["control"]))
        if lacking:
            raise SystemExit(f"{EXPERIMENT}: the night of {day.date()} lacks {sorted(lacking)[:5]}; run --fetch-only")
        bars = pd.read_parquet(path) if path.exists() else pd.DataFrame(columns=["sym", "t", "o", "c", "v", "vw"])
        by = {s: g.set_index("t").sort_index()[["o", "c", "v", "vw"]] for s, g in bars.groupby("sym")}
        empty = pd.DataFrame(columns=["o", "c", "v", "vw"], index=pd.DatetimeIndex([]), dtype=float)
        for s in need["control"]:
            measured[(s, j)] = night(by.get(s, empty), spy, _at(day, CONTROL_A), nxt, cfg)
        for s, a in need["event"].items():
            ev_rows.append({"key": (s, j), **night(by.get(s, empty), spy, pd.Timestamp(a), nxt, cfg)})
    keyed = {r.pop("key"): r for r in ev_rows}
    meas = pd.DataFrame([keyed[(e.ticker, e.k)] for e in ev.itertuples()], index=ev.index) if len(ev) else \
        pd.DataFrame(index=ev.index)
    ev = pd.concat([ev, meas], axis=1)
    by_id = ev.set_index("event_id")["ticker"].to_dict() if len(ev) else {}
    ctl = pd.DataFrame([{"event_id": i, "night": sessions[j], **{k: v for k, v in measured[(by_id[i], j)].items()
                                                                if k in ("reaction", "entry", "exit")}}
                        for i, j in p["pairs"]], columns=["event_id", "night", "reaction", "entry", "exit"])
    return {"sessions": pd.Series(sessions, name="session"), "events": ev, "controls": ctl,
            "unresolved": p["unresolved"], "members_sha256": p["members_sha256"],
            "suppressed_by_dedupe": p["suppressed_by_dedupe"]}


def fingerprint(ds: dict, through: str) -> str | None:
    return registry.input_fingerprint({k: ds[k] for k in ("sessions", "events", "controls")} |
                                      {"unresolved": ds["unresolved"], "members": ds["members_sha256"]},
                                      through=through)


def size(cfg: dict, window: list[str]) -> dict:
    """Counts only: events per year, requests by kind and the estimated hours; downloads no minute bar."""
    p = plan(cfg, window)
    ev = p["events"]
    control_req = sum(math.ceil(len(n["control"]) / CHUNK) + 1 for n in p["nights"].values() if n["control"])
    months = len({p["sessions"][j].strftime("%Y-%m") for j in p["nights"]})
    req = {"event_nights": int(len(ev)), "control_nights": control_req, "spy_months": 2 * months}
    hours = sum(req.values()) * EST_SECONDS_PER_REQUEST / 3600
    by_year = ({str(y): int(n) for y, n in pd.DatetimeIndex(ev["day"]).year.value_counts().sort_index().items()}
               if len(ev) else {})
    return {"events_by_year": by_year, "requests": req, "estimated_hours": round(hours, 2),
            "unresolved_cik": p["unresolved"], "over_budget": hours > MAX_HOURS}


# --- develop and holdout ----------------------------------------------------------------------------------------

def tbill_or_exit(window: list[str]) -> float:
    rate, reason = cash_hurdle.cash_rate(cash_hurdle.tbill(), *window)
    if reason:
        raise SystemExit(f"{EXPERIMENT}: {reason}; not evaluated")
    return rate


def check_coverage(ds: dict, cfg: dict) -> None:
    """Develop runs only on a dataset whose coverage step passed: the committed coverage file, same fingerprint."""
    if not COVERAGE.exists():
        raise SystemExit(f"{EXPERIMENT}: no coverage file; run --coverage first (no trial before it)")
    cov = json.loads(COVERAGE.read_text(encoding="utf-8"))
    if not cov.get("passed"):
        raise SystemExit(f"{EXPERIMENT}: the coverage step failed; a data fix comes before any trial")
    if cov.get("fingerprint") != fingerprint(ds, cfg["dev"][1]) or cov.get("fingerprint") is None:
        raise SystemExit(f"{EXPERIMENT}: the coverage file is for other data; re-run --coverage")


def develop(cfg: dict, ds: dict | None = None) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    provenance = registry.provenance_start()
    tbill = tbill_or_exit(cfg["dev"])
    family_srs(cfg)   # a family row with no per-period Sharpe stops here, before any trial is appended (#3455)
    ds = ds or load_dataset(cfg, cfg["dev"])
    check_coverage(ds, cfg)
    runs, rows, trials = {}, [], []
    for g in cfg["grid"]:
        r = run_config(ds, cfg["dev"], g["direction"], g["threshold"], cfg)
        runs[(g["direction"], g["threshold"])] = r
        rows.append({"experiment": EXPERIMENT, "at": at, "kind": "equity_study", "config": g,
                     "start": cfg["dev"][0], "end": cfg["dev"][1], "events": r["net"]["n"], "sharpe": r["sharpe"],
                     "t_stat": r["net"]["t"], "annual_pct": round(r["cagr"] * 100, 2), "max_drawdown": r["max_dd"],
                     "sr_per_period": _sr_per_period(r["daily"])})
        trials.append({**g, "net": r["net"], "control": r["control"], "sharpe": r["sharpe"], "cagr": r["cagr"],
                       "max_dd": r["max_dd"], "active_sessions": r["active_sessions"]})
    registry.append_trials(rows, fingerprint(ds, cfg["dev"][1]), provenance, path=TRIALS)
    best = max(cfg["grid"], key=lambda g: runs[(g["direction"], g["threshold"])]["net"]["t"])
    r = runs[(best["direction"], best["threshold"])]
    srs = family_srs(cfg)
    dsr = float(metrics.dsr(r["daily"], srs))
    min_dsr = registry.DEFAULT_PROMOTION["min_dsr"]
    checks = {"net": r["net"]["mean_bp"] > 0 and r["net"]["t"] >= cfg["develop_t"],
              "control": (r["control"]["mean_bp"] > 0 and r["control"]["t"] >= cfg["control_t_develop"]
                          and r["control"]["n"] >= cfg["min_controlled_events"]),
              "events": r["net"]["n"] >= cfg["min_dev_events"],
              "excess": r["cagr"] - tbill >= cfg["min_excess_over_cash"], "dsr": dsr >= min_dsr}
    cleared = all(checks.values())
    reason = (f"Dev window ({cfg['dev'][0]}..{cfg['dev'][1]}), 4 trials, selected {best['direction']} at "
              f"{best['threshold']:.0%}: {summary_line(r, tbill)}; dev DSR {dsr:.3f} vs {min_dsr} over {len(srs)} "
              "family trials. " + ("Develop bar MET; the forward holdout is looked at once on or after "
                                    f"{cfg['look_after']}, after its research-review." if cleared else
                                    "Develop bar NOT MET (" + ", ".join(k for k, v in checks.items() if not v)
                                    + "); holdout refused."))
    return {"experiment": EXPERIMENT, "study": STUDY, "developed_at": at, "trials": trials,
            "sample": {"dev": {"events_found": int(len(ds["events"])), "unresolved_cik": ds["unresolved"],
                               "members_sha256": ds["members_sha256"]}},
            "dev_lookahead": {"status": "unchecked", "reason": "event study on minute bars: the time joins (signal "
                              "bars end at a + 29, entry from a + 30, the control's side from its own move) are "
                              "unit-tested in tests/research/studies/test_earnings_night_reaction.py"},
            "rules": {"selected": {**best, "net": r["net"], "control": r["control"], "sharpe": r["sharpe"],
                                   "cagr": r["cagr"], "max_dd": r["max_dd"], "dev_dsr": round(dsr, 4)},
                      "cleared_develop_bar": cleared, "checks": checks, "tbill": tbill, "family_trials": len(srs)},
            "summary": {"verdict_reason": reason}, "verdict": "in-progress" if cleared else "no edge",
            "holdout_look_from": str(cfg["look_after"]), "holdout": None}


def summary_line(r: dict, tbill: float | None) -> str:
    return (f"{r['net']['n']} events, net {r['net']['mean_bp']} bp per event (date t {r['net']['t']}); minus the "
            f"control {r['control']['mean_bp']} bp over {r['control']['n']} controlled events (t {r['control']['t']}); "
            f"sleeve Sharpe {r['sharpe']}, CAGR {r['cagr'] * 100:.2f}% vs T-bill {(tbill or 0) * 100:.2f}%, max DD "
            f"{r['max_dd'] * 100:.2f}%")


def holdout(res: dict, cfg: dict, force: bool, ds: dict | None = None, today: date | None = None) -> dict:
    if not (res.get("rules") or {}).get("cleared_develop_bar"):
        raise SystemExit(f"{EXPERIMENT}: below the develop bar; the holdout is never looked at")
    if res.get("holdout") and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated; re-running needs --force and is "
                         "recorded as contaminated")
    early = (today or date.today()) < cfg["look_after"]
    if early and not force:
        raise SystemExit(f"{EXPERIMENT}: the forward holdout is looked at on or after {cfg['look_after']}")
    review = registry.holdout_review(EXPERIMENT)
    tbill = tbill_or_exit(cfg["holdout"])
    sel = res["rules"]["selected"]
    ds = ds or load_dataset(cfg, cfg["holdout"], fetch_ok=True)
    if res.get("holdout"):
        res.setdefault("previous_holdouts", []).append(res["holdout"])
    r = run_config(ds, cfg["holdout"], sel["direction"], float(sel["threshold"]), cfg)
    checks = {"net": r["net"]["mean_bp"] > 0 and r["net"]["t"] >= cfg["holdout_t"],
              "control": (r["control"]["mean_bp"] > 0 and r["control"]["t"] >= cfg["control_t_holdout"]
                          and r["control"]["n"] >= cfg["min_controlled_events"]),
              "events": r["net"]["n"] >= cfg["min_holdout_events"],
              "excess": r["cagr"] - tbill >= cfg["min_excess_over_cash"], "max_dd": r["max_dd"] > cfg["holdout_max_dd"]}
    contaminated = bool(force)
    passed = not contaminated and all(checks.values())
    line = f"holdout ({cfg['holdout'][0]}..{cfg['holdout'][1]}): {summary_line(r, tbill)}"
    res["holdout"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "review": review,
                      "selected": {"net": r["net"], "control": r["control"], "sharpe": r["sharpe"], "cagr": r["cagr"],
                                   "max_dd": r["max_dd"], "summary_line": line},
                      "tbill": tbill, "checks": checks, "early_look": early, "contaminated": contaminated,
                      "looks": len(res.get("previous_holdouts") or []) + 1}
    res["contaminated"] = contaminated or bool(res.get("contaminated"))
    res["verdict"] = "edge" if passed else "no edge"
    res["summary"]["verdict_reason"] = (f"{line}; verdict {'PASS' if passed else 'FAIL'}"
                                        + ("" if passed else " (" + ", ".join(k for k, v in checks.items() if not v)
                                           + (", contaminated" if contaminated else "") + ")") + ".")
    return res


def write_markdown(res: dict, path: Path) -> None:
    lines = [f"# {EXPERIMENT}", "", res["summary"]["verdict_reason"], "",
             "## Development trials (35 bp round trip stressed, $50,000 sleeve)", "",
             "| Direction | Threshold | Events | Net bp / event | Date t | Minus control bp | Control t | Controlled | "
             "Sharpe | CAGR | Max DD |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for t in res.get("trials") or []:
        lines.append(f"| {t['direction']} | {t['threshold']:.0%} | {t['net']['n']} | {t['net']['mean_bp']} | "
                     f"{t['net']['t']} | {t['control']['mean_bp']} | {t['control']['t']} | {t['control']['n']} | "
                     f"{t['sharpe']} | {t['cagr'] * 100:.2f}% | {t['max_dd'] * 100:.2f}% |")
    if res.get("holdout"):
        h = res["holdout"]
        lines += ["", "## Holdout", "", f"Evaluated {h['at']} (review {h['review']}): {h['selected']['summary_line']}."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m lab.research.studies.earnings_night_reaction")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--size", action="store_true", help="counts and estimated hours only; no minute bar")
    mode.add_argument("--fetch-only", action="store_true", help="download the dev window's minutes; no statistic")
    mode.add_argument("--coverage", action="store_true", help="per-year coverage of the dev window; no trial")
    mode.add_argument("--holdout", action="store_true", help="the one forward look, on or after fixed.look_after")
    ap.add_argument("--force", action="store_true", help="re-run or an early look (recorded as contaminated)")
    args = ap.parse_args(argv)
    if args.holdout:
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    if args.size:
        out = size(cfg, cfg["dev"])
        print(json.dumps(out, indent=1))
        return 1 if out["over_budget"] else 0
    if args.fetch_only:
        ds = load_dataset(cfg, cfg["dev"], fetch_ok=True)
        print(f"{EXPERIMENT}: {len(ds['events'])} events and {len(ds['controls'])} control nights cached")
        return 0
    if args.coverage:
        ds = load_dataset(cfg, cfg["dev"])
        cov = {"experiment": EXPERIMENT, "window": cfg["dev"], "at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"), "fingerprint": fingerprint(ds, cfg["dev"][1]), "min_coverage": cfg["min_coverage"],
            "unresolved_cik": ds["unresolved"], "members_sha256": ds["members_sha256"],
            "after_hours_releases_suppressed_by_dedupe": ds.get("suppressed_by_dedupe"),
            **coverage(ds["events"], cfg["dev"], cfg["min_coverage"])}
        COVERAGE.write_text(json.dumps(cov, indent=1, default=str) + "\n", encoding="utf-8")
        print(f"{EXPERIMENT}: coverage {'passed' if cov['passed'] else 'FAILED (a data problem; no trial)'}: "
              + ", ".join(f"{y} {v['share']} of {v['events']}" for y, v in cov["by_year"].items()))
        return 0 if cov["passed"] else 1
    path = RESULTS / f"{STUDY}.json"
    prev = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if args.holdout:
        if not prev:
            raise SystemExit(f"{EXPERIMENT}: run develop before the holdout")
        res = holdout(prev, cfg, args.force)
    else:
        if prev.get("holdout"):
            raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated; a new dev run would re-select after it")
        res = develop(cfg)
    path.write_text(json.dumps(res, indent=1, default=str) + "\n", encoding="utf-8")
    write_markdown(res, RESULTS / f"{STUDY}.md")
    print(res["summary"]["verdict_reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

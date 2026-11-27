"""Study for queue row 91: the moving-average trend rule decided on the pre-open 24/7 mark or the prior close (#2926).

Pre-registered in ``lab/experiments/stock-trend-247-price.toml`` (2026-11-15); its notes hold the rule. For session d
and name i, hold 1/M while the decision price is above the mean of the N closes through d-1, else that slot is cash.
The two arms differ only in the decision price: the prior regular close, or the last pre-market trade 04:00-09:29 ET
(the stand-in for the 24/7 tokenized mark). Both fill at the 10:00-10:09 ET 1-minute VWAP. Prices are Alpaca SIP
(extended hours, adjustment "all"), parsed by the tokenized-gap-live-rule study and never requested past a window.

Usage:
    python -m lab.research.studies.stock_trend_247_price             # development window (records the 6 trials)
    python -m lab.research.studies.stock_trend_247_price --holdout   # the one forward look, on or after look_after
"""
from __future__ import annotations

import argparse
import json
import math
import time as clock
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timezone
from statistics import NormalDist

import pandas as pd

from lab.data import loaders as data
from lab.research import cash_hurdle, metrics, registry
from lab.research.studies import overnight_perp_lead as opl
from lab.research.studies import tokenized_gap_live_rule as tg

EXPERIMENT = "stock-trend-247-price"
STUDY = "stock_trend_247_price"
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
NY = tg.NY
CALENDAR = tg.CALENDAR
SESSIONS_PER_YEAR = 252
REQUEST_GAP = 0.35  # seconds between Alpaca requests: under its 200 a minute
RETRIES = 5
NORMAL = NormalDist()


def _clock(s: str) -> time:
    h, m = (int(x) for x in s.split(":"))
    return time(h, m)


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = dict(exp.fixed)
    return {
        "dev": list(exp.dev), "holdout": list(exp.holdout), "universe": list(exp.universe),
        "windows": [int(n) for n in f["windows"]], "arms": list(f["decision_prices"]), "candidate": f["candidate"],
        "entry_window": tuple(_clock(x) for x in f["entry_window_et"]),
        "minute_request": tuple(_clock(x) for x in f["minute_request_et"]),
        "close_lead_days": int(f["close_lead_days"]), "max_close_gap": int(f["max_close_gap"]),
        "max_mark_move": float(f["max_mark_move"]),
        "cost_base": float(f["cost_bps"]) / 1e4,
        "cost_per_side": float(f["cost_bps"]) * float(f["cost_stress"]) / 1e4,
        "min_excess_over_cash": float(f["min_excess_over_cash"]),
        "pair_t_develop": float(f["pair_t_develop"]), "pair_t_holdout": float(f["pair_t_holdout"]),
        "pair_alpha": float(f["pair_alpha"]),
        "look_after": date.fromisoformat(f["look_after"]),
        "book_family": list(f["book_family"]), "pair_family": list(f["pair_family"]),
        "dev_sessions": int(f["dev_sessions"]), "required_dev_sharpe": float(f["required_dev_sharpe"]),
        "hindsight_names": list(f["hindsight_names"]),
    }


# --- data -------------------------------------------------------------------------------------------------------

def _get(params: dict) -> dict:
    """One Alpaca bars request (the tokenized-gap study's endpoint and headers), paced and retried on HTTP 429."""
    from lab.trading import safety
    key, secret = safety.market_data_keys()
    req = urllib.request.Request(f"{tg.ALPACA_BARS}?{urllib.parse.urlencode(params)}",
                                 headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
    for attempt in range(RETRIES):
        clock.sleep(REQUEST_GAP)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == RETRIES - 1:
                raise
            clock.sleep(2 ** attempt * 5)
    raise RuntimeError("unreachable")


def fetch(symbols: list[str], timeframe: str, start: str, end: str) -> dict[str, list[dict]]:
    """Alpaca SIP bars (adjustment "all", as tokenized_gap_live_rule._fetch) of several symbols, every page."""
    out: dict[str, list[dict]] = {s: [] for s in symbols}
    token = None
    while True:
        q = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end, "feed": "sip",
             "adjustment": "all", "limit": 10000, **({"page_token": token} if token else {})}
        body = _get(q)
        for sym, rows in (body.get("bars") or {}).items():
            out.setdefault(sym, []).extend(rows)
        token = body.get("next_page_token")
        if not token:
            return out


def _utc(ts: pd.Timestamp) -> str:
    return ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def close_bounds(start: str, end: str, lead_days: int) -> tuple[str, str]:
    """Daily download bounds: ``lead_days`` calendar days before the window (the averages' history) to its last
    session's 16:00 ET, never later."""
    return _utc(pd.Timestamp(start, tz=NY) - pd.Timedelta(days=lead_days)), _utc(pd.Timestamp(f"{end} 16:00", tz=NY))


def minute_bounds(day: pd.Timestamp, window: tuple[time, time]) -> tuple[str, str]:
    """1-minute download bounds of one session: its pre-market from 04:00 ET to the end of the entry window."""
    d = day.strftime("%Y-%m-%d")
    return (_utc(pd.Timestamp(f"{d} {window[0].strftime('%H:%M')}", tz=NY)),
            _utc(pd.Timestamp(f"{d} {window[1].strftime('%H:%M')}", tz=NY)))


def _cached(path, build, fetched: set) -> object:
    """A cache part, stored with the date it was fetched (Alpaca's "all" adjustment is as of that day); the date
    joins ``fetched`` so a window built from parts fetched on different days can be refused (``one_basis``)."""
    if path.exists():
        part = json.loads(path.read_text(encoding="utf-8"))
    else:
        part = {"fetched": date.today().isoformat(), "data": build()}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(part), encoding="utf-8")
    fetched.add(part["fetched"])
    return part["data"]


def one_basis(fetched: set) -> None:
    """Refuse a window whose cache parts were fetched on different days: a split or dividend between them would put
    the mark and the average on different adjustment bases (the pre_open arm only)."""
    if len(fetched) > 1:
        raise SystemExit(f"{EXPERIMENT}: cache parts fetched on {sorted(fetched)}; adjustment bases may differ. Delete "
                         "this window's alpaca-sip-*stock_trend_247_price* and lead files in data/cache and re-download")


def summarise(rows: list[dict], entry_window: tuple[time, time]) -> dict[str, dict]:
    """Per session date (ISO): the pre-market mark, its age (minutes from the mark bar's start to 09:30) and the
    entry-window VWAP, by tokenized_gap_live_rule.name_days."""
    minutes = tg.parse_minutes(rows)
    days = tg.name_days(minutes, entry_window)
    out = {}
    for d, v in days.items():
        f = minutes[minutes.index.date == d.date()]
        t = f.index.time
        pre = f[(t >= tg.PRE_OPEN[0]) & (t <= tg.PRE_OPEN[1])]
        age = None
        if len(pre):
            last = pre.index[-1]
            age = int((last.replace(hour=9, minute=30) - last).total_seconds() // 60)
        out[str(d.date())] = {"mark": v["mark"], "vwap": v["vwap"], "mark_age": age}
    return out


def session_part(names: list[str], days, cfg: dict) -> dict:
    """One month of sessions' marks and VWAPs. A session for which Alpaca returns no bar for any name is a
    missing session: the run stops before anything is cached, so it is never stored empty and frozen."""
    got: dict[str, dict] = {s: {} for s in names}
    for d in days:
        a, b = minute_bounds(d, cfg["minute_request"])
        bars = fetch(names, "1Min", a, b)
        if not any(bars.values()):
            raise SystemExit(f"{EXPERIMENT}: Alpaca returned no 1-minute bar for any name on {d.date()}; missing "
                             "session, nothing cached for its month")
        for sym, rows in bars.items():
            if sym in got:
                got[sym].update(summarise(rows, cfg["entry_window"]))
    return got


def load_dataset(cfg: dict, start: str, end: str) -> dict:
    """Daily closes (with the averages' lead) and per-session marks and VWAPs of the universe for one window."""
    names = list(dict.fromkeys([CALENDAR, *cfg["universe"]]))
    lo, hi = close_bounds(start, end, cfg["close_lead_days"])
    fetched: set = set()
    closes = {}
    for sym in names:
        path = data.CACHE / f"alpaca-sip-1Day-lead{cfg['close_lead_days']}-{sym}-{start}-{end}.json"
        closes[sym] = tg.parse_daily(_cached(path, lambda s=sym: fetch([s], "1Day", lo, hi)[s], fetched))
    cal = closes[CALENDAR].index
    sessions = cal[(cal >= pd.Timestamp(start)) & (cal <= pd.Timestamp(end))]
    opens: dict[str, dict] = {s: {} for s in names}
    for month, days in pd.Series(sessions, index=sessions).groupby(sessions.strftime("%Y-%m")):
        path = data.CACHE / f"alpaca-sip-1Min-open-{STUDY}-{month}-{start}-{end}.json"
        for sym, per_day in _cached(path, lambda days=days: session_part(names, days, cfg), fetched).items():
            opens.setdefault(sym, {}).update(per_day)
    one_basis(fetched)
    return {"closes": closes, "opens": opens}


# --- the rule ---------------------------------------------------------------------------------------------------

def panels(ds: dict, start: str, end: str, universe: list[str], max_gap: int) -> dict:
    """The calendar, the window's sessions and the close, mark, mark-age and VWAP panels (sessions x names). A
    missing close carries the last one for at most ``max_gap`` sessions; past that the name is unlisted."""
    cal = ds["closes"][CALENDAR].index
    sessions = cal[(cal >= pd.Timestamp(start)) & (cal <= pd.Timestamp(end))]
    closes = pd.DataFrame({s: ds["closes"][s] for s in universe}).reindex(cal).ffill(limit=max_gap)

    def field(key):
        return pd.DataFrame({s: {pd.Timestamp(d): (v or {}).get(key) for d, v in (ds["opens"].get(s) or {}).items()}
                             for s in universe}, dtype=float).reindex(index=sessions, columns=universe)
    return {"cal": cal, "sessions": sessions, "closes": closes, "mark": field("mark"), "vwap": field("vwap"),
            "mark_age": field("mark_age")}


def check_data(p: dict, max_move: float) -> None:
    """Refuse a window the rule cannot be scored on: SPY (the calendar) with no 10:00-10:09 VWAP on a session, or a
    mark more than ``max_move`` from the prior close (a sign that minutes and dailies sit on different bases)."""
    if CALENDAR in p["vwap"]:
        gone = p["vwap"].index[p["vwap"][CALENDAR].isna()]
        if len(gone):
            raise SystemExit(f"{EXPERIMENT}: {CALENDAR} has no 10:00-10:09 VWAP on {len(gone)} sessions, first "
                             f"{gone[0].date()}; missing data")
    prior = p["closes"].shift(1).reindex(p["sessions"])
    move = (p["mark"] / prior - 1).abs()
    bad = move.stack()
    bad = bad[bad > max_move]
    if len(bad):
        (d, sym), x = next(iter(bad.items()))
        raise SystemExit(f"{EXPERIMENT}: {len(bad)} name-days with |mark / prior close - 1| > {max_move}, first {sym} "
                         f"on {d.date()} ({x:.2f}); check the minute bars' adjustment")


def targets(p: dict, window: int, arm: str) -> pd.DataFrame:
    """Each session's target weights: 1/M for a name whose decision price is above its average through d-1."""
    prior = p["closes"].shift(1).reindex(p["sessions"])        # the regular close of d-1
    avg = p["closes"].rolling(window).mean().shift(1).reindex(p["sessions"])
    price = prior if arm == "close" else p["mark"].where(p["mark"].notna(), prior)
    held = (price > avg) & avg.notna()
    listed = prior.notna().sum(axis=1).clip(lower=1)
    return held.astype(float).div(listed, axis=0)


def simulate(p: dict, window: int, arm: str, cost: float) -> dict:
    """The book's daily net return over the window's sessions, and its turnover and holdings."""
    tgt, vwap = targets(p, window, arm), p["vwap"]
    chain = vwap.ffill()
    sessions = p["sessions"]
    w = pd.Series(0.0, index=tgt.columns)
    daily = pd.Series(0.0, index=sessions)
    turnover, held = 0.0, []
    for k, d in enumerate(sessions):
        if k == len(sessions) - 1:  # the window ends: close everything at this session's window, no new leg
            new = w * 0.0
        else:
            new = tgt.loc[d].where(vwap.loc[d].notna(), w)  # no trade in the entry window: the weight stays
        traded = float((new - w).abs().sum())
        turnover += traded
        ret = -cost * traded
        if k < len(sessions) - 1:
            leg = (chain.loc[sessions[k + 1]] / chain.loc[d] - 1).fillna(0.0)
            ret += float((new * leg).sum())
            held.append(int((new > 0).sum()))
        daily.loc[d] = ret
        w = new
    years = max(len(sessions) / SESSIONS_PER_YEAR, 1e-9)
    return {"daily": daily, "turnover_per_year": round(turnover / years, 2),
            "mean_names_held": round(sum(held) / len(held), 2) if held else 0.0}


def spy_legs(p: dict, ds: dict) -> pd.Series:
    """SPY's own 10:00-VWAP to next 10:00-VWAP return per session (the benchmark of the alpha t)."""
    v = pd.Series({pd.Timestamp(d): (x or {}).get("vwap") for d, x in (ds["opens"].get(CALENDAR) or {}).items()},
                  dtype=float).reindex(p["sessions"]).ffill()
    return (v.shift(-1) / v - 1).fillna(0.0)


def equal_weight_hold(p: dict) -> pd.Series:
    """Equal-weight buy-and-hold of the same names over the same legs: 1/M in every listed name, no cost (report)."""
    chain = p["vwap"].ffill()
    legs = (chain.shift(-1) / chain - 1)
    listed = p["closes"].shift(1).reindex(p["sessions"]).notna() & chain.notna()
    m = listed.sum(axis=1).clip(lower=1)
    out = (legs.where(listed, 0.0).fillna(0.0).sum(axis=1) / m)
    out.iloc[-1] = 0.0
    return out


def pair_test(a: pd.Series, b: pd.Series) -> dict:
    """The pre-stated arm comparison: D = b - a per session, its mean (bp), Newey-West HAC t and nonzero sessions."""
    d = b - a
    return {"mean_bp": round(float(d.mean()) * 1e4, 4), "hac_t": round(metrics.newey_west_t(d), 3),
            "sessions": int(len(d)), "nonzero_sessions": int((d.abs() > 1e-12).sum())}


def select(sharpes: dict) -> int:
    """N*: the window with the highest mean of the two arms' stressed Sharpes, ties to the longer window."""
    return max(sharpes, key=lambda n: (sum(sharpes[n].values()) / len(sharpes[n]), n))


def missing_report(p: dict, windows: list[int]) -> dict:
    """Report-only, by year: per window, the share of eligible name-days with no pre-market mark (the pre_open arm
    then uses the prior close) and the share the arms split; the median mark age; the share of listed name-days
    with no entry-window VWAP."""
    prior = p["closes"].shift(1).reindex(p["sessions"])
    no_mark = p["mark"].isna()
    year = p["sessions"].year
    out = {"by_window": {}}
    for n in windows:
        avg = p["closes"].rolling(n).mean().shift(1).reindex(p["sessions"])
        eligible = avg.notna()
        mark = p["mark"].where(~no_mark, prior)
        split = ((prior > avg) != (mark > avg)) & eligible
        rows = {}
        for y in sorted(set(year)):
            e = eligible[year == y]
            k = int(e.values.sum())
            rows[int(y)] = {"eligible_name_days": k,
                            "no_mark_share": round(float((no_mark[year == y] & e).values.sum()) / k, 4) if k else None,
                            "disagree_share": round(float(split[year == y].values.sum()) / k, 4) if k else None}
        out["by_window"][n] = rows
    listed = prior.notna()
    ages = p["mark_age"].where(listed).stack()
    out["mark_age_median_by_year"] = {int(y): float(v) for y, v in
                                      ages.groupby(ages.index.get_level_values(0).year).median().items()}
    k = int(listed.values.sum())
    out["no_vwap_share"] = round(float((p["vwap"].isna() & listed).values.sum()) / k, 4) if k else None
    return out


# --- statistics and the gate ------------------------------------------------------------------------------------

def daily_srs(rows: list[dict]) -> list[float]:
    """Per-session Sharpes of trial rows, all on one daily basis: a row's sr_per_period, or its annual Sharpe over
    the root of 252. Every book-family member is a daily backtest; a row with neither is refused."""
    out = []
    for row in rows:
        if row.get("sr_per_period") is not None:
            out.append(float(row["sr_per_period"]))
        elif row.get("sharpe") is not None:
            out.append(float(row["sharpe"]) / math.sqrt(SESSIONS_PER_YEAR))
        else:
            raise SystemExit(f"{EXPERIMENT}: trial of {row.get('experiment')} has no Sharpe")
    return out


def book_srs(cfg: dict) -> list[float]:
    """The book's deflation set: this experiment's trials and the moving-average family's (fixed.book_family)."""
    return daily_srs(registry.family_rows(EXPERIMENT, cfg["book_family"]))


def required_sharpe(srs: list[float], n_extra: int, n_sessions: int, min_dsr: float) -> float:
    """The annual Sharpe a normal daily series of ``n_sessions`` needs for a DSR of ``min_dsr`` against ``srs`` plus
    ``n_extra`` trials not yet run (counted in N only): Bailey & Lopez de Prado's PSR solved for the Sharpe."""
    star = metrics.expected_max_sr(srs, n_trials=len(srs) + n_extra)
    z = NORMAL.inv_cdf(min_dsr)
    lo, hi = star, star + 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if (mid - star) * math.sqrt(n_sessions - 1) / math.sqrt(1 + mid ** 2 / 2) >= z:
            hi = mid
        else:
            lo = mid
    return hi * math.sqrt(SESSIONS_PER_YEAR)


def pair_t_bar(cfg: dict) -> float:
    """The pair test's develop bar: fixed.pair_t_develop, or the one-sided Bonferroni t over the overnight family's
    distinct trials plus this experiment's three pair tests if that is higher (it only tightens)."""
    looks = len(registry.family_rows(cfg["pair_family"][0], cfg["pair_family"][1:])) + len(cfg["windows"])
    return max(cfg["pair_t_develop"], NORMAL.inv_cdf(1 - cfg["pair_alpha"] / looks))


def gate_alpha_t(r: pd.Series, bench: pd.Series, rf: pd.Series) -> dict:
    """Alpha t as the gate scores it (registry.verdict, ADR 0027): the lower of the raw alpha t and the alpha t of
    the excess return on the benchmark's excess, so a book part in cash is not credited rf x (1 - beta)."""
    raw = metrics.alpha_beta(r, bench, SESSIONS_PER_YEAR)
    ex = metrics.excess_summary(r, rf, bench)
    return {"raw_alpha_t": raw["alpha_t"], "excess_alpha_t": ex.get("alpha_t"), "beta": ex.get("beta"),
            "alpha_t": min(raw["alpha_t"] or 0.0, ex.get("alpha_t") or 0.0)}


def tbill_or_exit(window: list[str]) -> tuple[pd.Series, float]:
    """The 13-week T-bill series and its mean over ``window``, refused before any data loads when it does not cover
    the window (as registry._excess does), so a stale series never spends the one look."""
    series = cash_hurdle.tbill()
    rate, reason = cash_hurdle.cash_rate(series, *window)
    if reason:
        raise SystemExit(f"{EXPERIMENT}: {reason}; not evaluated")
    return series, rate


def _sr_per_period(daily: pd.Series) -> float | None:
    sd = float(daily.std())
    return round(float(daily.mean()) / sd, 6) if len(daily) > 1 and sd > 0 else None


def _line(s: dict, tbill: float | None) -> str:
    return (f"Sharpe {s['sharpe']}, CAGR {s['cagr'] * 100:.2f}% vs T-bill {(tbill or 0) * 100:.2f}%, "
            f"max DD {s['max_dd'] * 100:.2f}%")


def develop(cfg: dict, ds: dict | None = None) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    provenance = registry.provenance_start()
    _, tbill = tbill_or_exit(cfg["dev"])
    ds = ds or load_dataset(cfg, *cfg["dev"])
    p = panels(ds, *cfg["dev"], cfg["universe"], cfg["max_close_gap"])
    check_data(p, cfg["max_mark_move"])
    sims, rows, sharpes, trials = {}, [], {}, []
    for n in cfg["windows"]:
        for arm in cfg["arms"]:
            sim = simulate(p, n, arm, cfg["cost_per_side"])
            s = opl.stats(sim["daily"])
            sims[(n, arm)] = sim
            sharpes.setdefault(n, {})[arm] = s["sharpe"]
            config = {"window": n, "decision_price": arm}
            rows.append({"experiment": EXPERIMENT, "at": at, "kind": "alpha_study", "config": config,
                         "start": cfg["dev"][0], "end": cfg["dev"][1], "events": s["sessions"],
                         "sharpe": s["sharpe"], "t_stat": s["t_stat"], "annual_pct": round(s["cagr"] * 100, 2),
                         "max_drawdown": s["max_dd"], "sr_per_period": _sr_per_period(sim["daily"])})
            trials.append({**config, **s, "turnover_per_year": sim["turnover_per_year"],
                           "mean_names_held": sim["mean_names_held"]})
    registry.append_trials(rows, registry.input_fingerprint({"dataset": ds}, through=cfg["dev"][1]), provenance,
                           path=TRIALS)
    best = select(sharpes)
    cand_arm = cfg["candidate"]
    cand = sims[(best, cand_arm)]["daily"]
    s = opl.stats(cand)
    pairs = {n: pair_test(sims[(n, "close")]["daily"], sims[(n, cand_arm)]["daily"]) for n in cfg["windows"]}
    pair, t_bar = pairs[best], pair_t_bar(cfg)
    srs = book_srs(cfg)
    dsr = float(metrics.dsr(cand, srs))
    min_dsr = registry.DEFAULT_PROMOTION["min_dsr"]
    checks = {"dsr": dsr >= min_dsr,
              "excess": tbill is not None and s["cagr"] - tbill >= cfg["min_excess_over_cash"],
              "pair": pair["hac_t"] >= t_bar and pair["mean_bp"] > 0,
              "pair_every_window": all(v["mean_bp"] > 0 for v in pairs.values())}
    cleared = all(checks.values())
    spy, ew = spy_legs(p, ds), equal_weight_hold(p)
    sub = [x for x in cfg["universe"] if x not in cfg["hindsight_names"]]
    ps = panels(ds, *cfg["dev"], sub, cfg["max_close_gap"])
    without = {n: pair_test(simulate(ps, n, "close", cfg["cost_per_side"])["daily"],
                            simulate(ps, n, cand_arm, cfg["cost_per_side"])["daily"]) for n in cfg["windows"]}
    report = {"pair_by_window": pairs, "pair_without_hindsight_names": without,
              "base_cost": opl.stats(simulate(p, best, cand_arm, cfg["cost_base"])["daily"]),
              "vs_spy": metrics.alpha_beta(cand, spy, SESSIONS_PER_YEAR), "spy_cagr": opl.stats(spy)["cagr"],
              "vs_equal_weight_hold": metrics.alpha_beta(cand, ew, SESSIONS_PER_YEAR),
              "equal_weight_hold_cagr": opl.stats(ew)["cagr"], "missing": missing_report(p, cfg["windows"])}
    reason = (f"Dev window ({cfg['dev'][0]}..{cfg['dev'][1]}), {len(rows)} trials, N* = {best}: the 24/7 arm "
              f"{_line(s, tbill)}; minus the close arm {pair['mean_bp']} bp per session, HAC t {pair['hac_t']} vs "
              f"{t_bar:.2f}; dev DSR {dsr:.3f} vs {min_dsr} over {len(srs)} book-family trials. "
              + (f"Develop bar MET; the forward holdout is looked at once on or after {cfg['look_after']}, after its "
                 "research-review." if cleared else
                 "Develop bar NOT MET (" + ", ".join(k for k, v in checks.items() if not v) + "); holdout refused."))
    return {"experiment": EXPERIMENT, "study": STUDY, "developed_at": at, "sample": {"dev": report},
            "trials": trials, "hindsight_names": cfg["hindsight_names"],
            "rules": {"selected": {"window": best, "decision_price": cand_arm, **s, "dev_dsr": round(dsr, 4),
                                   "pair": pair, "pair_t_bar": round(t_bar, 3)},
                      "cleared_develop_bar": cleared, "checks": checks, "tbill": tbill, "family_trials": len(srs)},
            "summary": {"verdict_reason": reason}, "verdict": "in-progress" if cleared else "no edge",
            "holdout_look_from": str(cfg["look_after"]), "holdout": None}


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
    rf, tbill = tbill_or_exit(cfg["holdout"])
    best = int(res["rules"]["selected"]["window"])
    ds = ds or load_dataset(cfg, *cfg["holdout"])
    p = panels(ds, *cfg["holdout"], cfg["universe"], cfg["max_close_gap"])
    check_data(p, cfg["max_mark_move"])
    if res.get("holdout"):
        res.setdefault("previous_holdouts", []).append(res["holdout"])
    close = simulate(p, best, "close", cfg["cost_per_side"])["daily"]
    cand = simulate(p, best, cfg["candidate"], cfg["cost_per_side"])["daily"]
    spy = spy_legs(p, ds)
    s, pair = opl.stats(cand), pair_test(close, cand)
    ex = metrics.excess_summary(cand, rf, spy)
    alpha = gate_alpha_t(cand, spy, rf)
    bar = registry.DEFAULT_PROMOTION
    checks = {"sharpe": (ex.get("sharpe") or 0.0) >= bar["min_holdout_sharpe"],
              "t": (ex.get("t_stat") or 0.0) >= bar["min_holdout_t"],
              "alpha_t": alpha["alpha_t"] >= bar["min_holdout_alpha_t"],
              "max_dd": s["max_dd"] > bar["max_holdout_dd"], "sessions": s["sessions"] >= bar["min_holdout_days"],
              "excess": tbill is not None and s["cagr"] - tbill >= cfg["min_excess_over_cash"],
              "pair": pair["hac_t"] >= cfg["pair_t_holdout"] and pair["mean_bp"] > 0}
    contaminated = bool(force)
    passed = not contaminated and all(checks.values())
    line = (f"holdout ({cfg['holdout'][0]}..{cfg['holdout'][1]}), N* = {best}: {_line(s, tbill)}, Sharpe over "
            f"T-bill {ex.get('sharpe')}, t {ex.get('t_stat')}, alpha t {alpha['alpha_t']:.3f}; minus the close arm "
            f"{pair['mean_bp']} bp per session, HAC t {pair['hac_t']}")
    res["holdout"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "review": review,
                      "selected": {**s, "excess": ex, "tbill": tbill, "alpha": alpha, "pair": pair,
                                   "summary_line": line, "close_arm": opl.stats(close)},
                      "checks": checks, "early_look": early, "contaminated": contaminated,
                      "looks": len(res.get("previous_holdouts") or []) + 1}
    res["contaminated"] = contaminated or bool(res.get("contaminated"))
    res["verdict"] = "edge" if passed else "no edge"
    res["summary"]["verdict_reason"] = (f"{line}; verdict {'PASS' if passed else 'FAIL'}"
                                        + ("" if passed else " (" + ", ".join(k for k, v in checks.items() if not v)
                                           + (", contaminated" if contaminated else "") + ")") + ".")
    return res


def write_markdown(res: dict, path) -> None:
    lines = [f"# {EXPERIMENT}", "", res["summary"]["verdict_reason"], "",
             "## Development trials (10 bp/side stressed)", "",
             "| N | Decision price | Sharpe | CAGR | Max DD | Turnover / yr | Names held |", "|---|---|---|---|---|---|---|"]
    for t in res.get("trials") or []:
        lines.append(f"| {t['window']} | {t['decision_price']} | {t['sharpe']} | {t['cagr'] * 100:.2f}% | "
                     f"{t['max_dd'] * 100:.2f}% | {t['turnover_per_year']} | {t['mean_names_held']} |")
    d = res["sample"]["dev"]

    def fmt(pairs):
        return ", ".join(f"N {n}: {v['mean_bp']} bp, t {v['hac_t']}, {v['nonzero_sessions']} nonzero"
                         for n, v in pairs.items())
    lines += ["", "Diagnostics (dev, report only, never bars; DSR and excess over T-bills are not evidence on this "
              "hindsight universe):", "",
              f"- 24/7 minus close by window: {fmt(d['pair_by_window'])}.",
              f"- The same without {', '.join(res['hindsight_names'])}: {fmt(d['pair_without_hindsight_names'])}.",
              f"- Base-cost Sharpe {d['base_cost']['sharpe']}; vs SPY's legs beta {d['vs_spy']['beta']}, alpha t "
              f"{d['vs_spy']['alpha_t']} (SPY CAGR {d['spy_cagr'] * 100:.2f}%); vs equal-weight buy-and-hold of the "
              f"same names beta {d['vs_equal_weight_hold']['beta']}, alpha t {d['vs_equal_weight_hold']['alpha_t']} "
              f"(its CAGR {d['equal_weight_hold_cagr'] * 100:.2f}%).",
              f"- No entry VWAP on {d['missing']['no_vwap_share']} of listed name-days; median mark age by year "
              f"(minutes before 09:30): {d['missing']['mark_age_median_by_year']}.",
              "", "| N | Year | Eligible name-days | No mark | Arms split |", "|---|---|---|---|---|"]
    for n, years in d["missing"]["by_window"].items():
        for y, v in years.items():
            lines.append(f"| {n} | {y} | {v['eligible_name_days']} | {v['no_mark_share']} | {v['disagree_share']} |")
    if res.get("holdout"):
        h = res["holdout"]
        lines += ["", "## Holdout", "", f"Evaluated {h['at']} (review {h['review']}): {h['selected']['summary_line']}."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m lab.research.studies.stock_trend_247_price")
    ap.add_argument("--holdout", action="store_true", help="the one forward look, on or after fixed.look_after")
    ap.add_argument("--force", action="store_true", help="re-run or an early look (recorded as contaminated)")
    args = ap.parse_args(argv)
    if args.holdout:
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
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


if __name__ == "__main__":
    main()
